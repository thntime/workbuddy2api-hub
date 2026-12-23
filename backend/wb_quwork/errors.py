# -*- coding: utf-8 -*-
"""QuWork 出口的异常类型（自旧 wb_quwork.py 原样拆出）。"""


class QuWorkError(Exception):
    """所有 QuWork 出口异常的基类。"""


class QuWorkBadRequest(QuWorkError):
    pass


class QuWorkAuthError(QuWorkError):
    pass


class QuWorkUnavailable(QuWorkError):
    pass


class QuWorkBusy(QuWorkUnavailable):
    pass


class QuWorkNotFound(QuWorkError):
    pass


class QuWorkConflict(QuWorkError):
    pass


class QuWorkUpstreamError(QuWorkError):
    def __init__(self, message, status=502, code=""):
        super().__init__(message)
        self.status = status
        self.code = code
