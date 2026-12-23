# -*- coding: utf-8 -*-
"""Phanthy 出口的 Ed25519 与 DER/base64url 助手（纯 Python 3.9 标准库）。

只实现 RFC 8032 §5.1 的 PureEd25519（无 prehash、无 context），以及
SPKI / PKCS#8 DER 和严格 base64url 编解码。所有公钥、seed、签名参数
均接受 bytes-like，返回值固定为 bytes 或 str。

纯 Python 大整数运算不是恒定时间实现，不用于抵御本地侧信道。
"""

import base64
import hashlib
import secrets

__all__ = [
    "generate_keypair",
    "public_key_from_seed",
    "private_scalar_from_seed",
    "sign",
    "verify",
    "b64url_encode",
    "b64url_decode",
    "spki_from_raw",
    "raw_from_spki",
    "pkcs8_from_seed",
    "seed_from_pkcs8",
    "installation_id_from_public",
]

# edwards25519 参数（RFC 8032 §5.1）。
_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_TWO_D = (2 * _D) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)
_BASE_X = 15112221349535400772501151409588531511454012693041857206046113283949847762202
_BASE_Y = 46316835694926478169428394003475163141307993866256225615783033603165251855960
_BASE = (_BASE_X, _BASE_Y, 1, (_BASE_X * _BASE_Y) % _P)
_IDENTITY = (0, 1, 1, 0)

_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
_PKCS8_PREFIX = bytes.fromhex("302e020100300506032b657004220420")
_B64URL_ALPHABET = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def _as_bytes(value, name, length=None):
    """把 bytes-like 转成 bytes，并可校验精确长度；错误类型抛 TypeError，坏长度抛 ValueError。"""
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise TypeError("%s must be bytes-like" % name)
    raw = bytes(value)
    if length is not None and len(raw) != length:
        raise ValueError("%s must be exactly %d bytes, got %d" % (name, length, len(raw)))
    return raw


def _expand_seed(seed):
    """展开已校验的 32 字节 seed，返回 (clamped_scalar_int, nonce_prefix_bytes)。"""
    digest = hashlib.sha512(seed).digest()
    scalar = bytearray(digest[:32])
    scalar[0] &= 248
    scalar[31] &= 127
    scalar[31] |= 64
    return int.from_bytes(scalar, "little"), digest[32:]


def _point_add(left, right):
    """扩展齐次坐标下的完整点加法（RFC 8032 §5.1.4，a=-1）。"""
    x1, y1, z1, t1 = left
    x2, y2, z2, t2 = right
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (t1 * _TWO_D * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _point_double(point):
    """扩展齐次坐标下的点倍加（RFC 8032 §5.1.4）。"""
    x, y, z, _ = point
    a = (x * x) % _P
    b = (y * y) % _P
    c = (2 * z * z) % _P
    h = (a + b) % _P
    xy = (x + y) % _P
    e = (h - xy * xy) % _P
    g = (a - b) % _P
    f = (c + g) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _scalar_mult(scalar, point):
    """计算 [scalar]point；point 为扩展齐次坐标，scalar 为非负整数。"""
    result = _IDENTITY
    addend = point
    while scalar:
        if scalar & 1:
            result = _point_add(result, addend)
        scalar >>= 1
        if scalar:
            addend = _point_double(addend)
    return result


def _encode_point(point):
    """把扩展齐次坐标点编为 32 字节 little-endian y + x 最低位。"""
    x, y, z, _ = point
    z_inv = pow(z, _P - 2, _P)
    x = (x * z_inv) % _P
    y = (y * z_inv) % _P
    encoded = bytearray(y.to_bytes(32, "little"))
    if x & 1:
        encoded[31] |= 0x80
    return bytes(encoded)


def _decode_point(encoded):
    """严格解码 32 字节 Ed25519 点；坏长度、坏点或非规范编码返回 None。"""
    if not isinstance(encoded, (bytes, bytearray, memoryview)):
        return None
    raw = bytes(encoded)
    if len(raw) != 32:
        return None
    value = int.from_bytes(raw, "little")
    sign = value >> 255
    y = value & ((1 << 255) - 1)
    if y >= _P:
        return None
    y2 = (y * y) % _P
    numerator = (y2 - 1) % _P
    denominator = (_D * y2 + 1) % _P
    if denominator == 0:
        return None
    x2 = (numerator * pow(denominator, _P - 2, _P)) % _P
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x) % _P != x2:
        x = (x * _SQRT_M1) % _P
    if (x * x) % _P != x2:
        return None
    if x == 0 and sign:
        return None
    if (x & 1) != sign:
        x = _P - x
    return (x, y, 1, (x * y) % _P)


def _is_identity(point):
    """判断扩展齐次坐标点是否为群恒等元 (0, 1)。"""
    x, y, z, _ = point
    return x % _P == 0 and (y - z) % _P == 0


def _points_equal(left, right):
    """不求逆比较两个扩展齐次坐标点是否相同。"""
    x1, y1, z1, _ = left
    x2, y2, z2, _ = right
    return ((x1 * z2 - x2 * z1) % _P == 0
            and (y1 * z2 - y2 * z1) % _P == 0)


def _is_prime_order(point):
    """判断点是否为非恒等的主子群点（[L]P == 0）；拒绝小阶与混合阶点。"""
    return not _is_identity(point) and _is_identity(_scalar_mult(_L, point))


def generate_keypair():
    """用 secrets 生成随机 Ed25519 seed 与对应 raw 公钥。

    返回: (seed32: bytes, public32: bytes)，两者均为 32 字节。
    seed32 是 RFC 8032 的 32 字节私钥种子，须保密；public32 是未封装公钥。
    """
    seed = secrets.token_bytes(32)
    return seed, public_key_from_seed(seed)


def public_key_from_seed(seed32):
    """从 32 字节 Ed25519 seed 推导 raw 公钥（RFC 8032 §5.1.5）。

    seed32: 32 字节 bytes-like 的私钥种子。
    返回: 32 字节 raw 公钥（不是 SPKI DER）。
    """
    seed = _as_bytes(seed32, "seed32", 32)
    scalar, _ = _expand_seed(seed)
    return _encode_point(_scalar_mult(scalar, _BASE))


def private_scalar_from_seed(seed32):
    """返回 seed 经 SHA-512 裁剪后的 Ed25519 私有标量（小端整数）。

    seed32: 32 字节 bytes-like 的私钥种子。
    返回: Python int，已清除低 3 位、清除最高位并置位 254 位；仅供内部使用。
    """
    seed = _as_bytes(seed32, "seed32", 32)
    scalar, _ = _expand_seed(seed)
    return scalar


def sign(seed32, message):
    """按 RFC 8032 §5.1.6 生成 PureEd25519 确定性签名。

    seed32: 32 字节 bytes-like 的私钥种子。
    message: 任意长度 bytes-like 消息。
    返回: 64 字节签名，前 32 字节为 ENC(R)，后 32 字节为 little-endian S。
    """
    seed = _as_bytes(seed32, "seed32", 32)
    msg = _as_bytes(message, "message")
    scalar, prefix = _expand_seed(seed)
    public = _encode_point(_scalar_mult(scalar, _BASE))
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % _L
    encoded_r = _encode_point(_scalar_mult(r, _BASE))
    k = int.from_bytes(
        hashlib.sha512(encoded_r + public + msg).digest(), "little") % _L
    s = (r + k * scalar) % _L
    return encoded_r + s.to_bytes(32, "little")


def verify(public32, message, signature):
    """校验 PureEd25519 签名（RFC 8032 §5.1.7）。

    public32: 32 字节 bytes-like 的 raw 公钥。
    message: 任意长度 bytes-like 消息。
    signature: 64 字节 bytes-like 签名，前 32 字节为 ENC(R)，后 32 字节为 S。
    返回 bool：成功为 True；坏类型、坏长度、S >= L、坏点、非规范编码、
    小阶或不在主子群的 A/R、以及等式不成立均返回 False，不抛异常。
    """
    try:
        public = _as_bytes(public32, "public32")
        msg = _as_bytes(message, "message")
        sig = _as_bytes(signature, "signature")
    except TypeError:
        return False
    if len(public) != 32 or len(sig) != 64:
        return False
    encoded_r = sig[:32]
    s = int.from_bytes(sig[32:], "little")
    if s >= _L:
        return False
    point_r = _decode_point(encoded_r)
    point_a = _decode_point(public)
    if point_r is None or point_a is None:
        return False
    if not _is_prime_order(point_r) or not _is_prime_order(point_a):
        return False
    k = int.from_bytes(
        hashlib.sha512(encoded_r + public + msg).digest(), "little") % _L
    left = _scalar_mult(s, _BASE)
    right = _point_add(point_r, _scalar_mult(k, point_a))
    return _points_equal(left, right)


def b64url_encode(raw):
    """把 bytes-like 编为无 '=' padding 的 URL-safe base64 字符串。"""
    data = _as_bytes(raw, "raw")
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64url_decode(text):
    """严格解码无 padding 的 base64url 文本为 bytes。

    text: str，仅允许 A-Z/a-z/0-9/'-'/'_'，不接受 '='、空白、'+'、'/'。
    空串返回 b''；长度 mod 4 == 1、非法字符或尾部未使用比特非零
    （非规范编码）时抛 ValueError；不是 str 时抛 TypeError。
    """
    if not isinstance(text, str):
        raise TypeError("text must be str")
    if not text:
        return b""
    for char in text:
        if char not in _B64URL_ALPHABET:
            raise ValueError("invalid base64url character")
    if len(text) % 4 == 1:
        raise ValueError("invalid base64url length")
    padded = text + "=" * ((4 - len(text) % 4) % 4)
    raw = base64.b64decode(
        padded.encode("ascii"), altchars=b"-_", validate=True)
    if b64url_encode(raw) != text:
        raise ValueError("non-canonical base64url trailing bits")
    return raw


def spki_from_raw(public32):
    """把 32 字节 raw Ed25519 公钥包成 DER SubjectPublicKeyInfo。

    返回 44 字节：前缀 302a300506032b6570032100 + raw 公钥。
    """
    public = _as_bytes(public32, "public32", 32)
    return _SPKI_PREFIX + public


def raw_from_spki(der):
    """从 DER SubjectPublicKeyInfo 取出 32 字节 raw Ed25519 公钥。

    仅接受长度 44、前缀为 302a300506032b6570032100 的 DER；否则抛 ValueError。
    """
    data = _as_bytes(der, "der")
    if len(data) != len(_SPKI_PREFIX) + 32 or not data.startswith(_SPKI_PREFIX):
        raise ValueError("invalid Ed25519 SPKI DER")
    return data[len(_SPKI_PREFIX):]


def pkcs8_from_seed(seed32):
    """把 32 字节 seed 包成 48 字节 DER PKCS#8 PrivateKeyInfo（Ed25519）。

    前缀为 302e020100300506032b657004220420，随后是 32 字节 seed。
    """
    seed = _as_bytes(seed32, "seed32", 32)
    return _PKCS8_PREFIX + seed


def seed_from_pkcs8(der):
    """从 48 字节 DER PKCS#8 取出 32 字节 Ed25519 seed。

    仅接受 Node 导出的 Ed25519 标准 48 字节形式（前缀
    302e020100300506032b657004220420）；其他长度或前缀抛 ValueError。
    """
    data = _as_bytes(der, "der")
    if len(data) != len(_PKCS8_PREFIX) + 32 or not data.startswith(_PKCS8_PREFIX):
        raise ValueError("invalid Ed25519 PKCS8 DER")
    return data[len(_PKCS8_PREFIX):]


def installation_id_from_public(public32):
    """生成安装标识："di_" + b64url(sha256(public32))。

    public32: 32 字节 bytes-like 的 raw 公钥。
    返回: 46 字符 ASCII str（"di_" + 43 字符无 padding base64url）。
    """
    public = _as_bytes(public32, "public32", 32)
    return "di_" + b64url_encode(hashlib.sha256(public).digest())
