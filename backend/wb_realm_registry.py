# -*- coding: utf-8 -*-
"""出口（realm）元数据单一来源 —— 结构评审 Step 1。

出口有哪些、顺序如何、各能力开关（API Key 可绑定、统一模型映射、活动历史
允许、是否需要配置启用）只在这里登记一份；其它模块从本表派生自己的常量
与可选项，不再各自手写一份字面量。

本模块只含静态数据和纯查询函数，不导入任何业务模块（wb_settings /
wb_realm_fallback / wb_activity / wb_management_pool 都会导入它），避免
循环依赖。

约定顺序：
  REALMS            intl, cn, codearts, raccoon, quwork（看板/出口选项顺序）
  KEY_REALMS        "", intl, cn, codearts, raccoon, quwork（含 "" = 跟随默认）
  UNIFIED_REALMS    cn, intl, codearts, raccoon, quwork 的集合
  ACTIVITY_REALMS   cn, intl, quwork（沿用旧 tuple 顺序，不随 REALMS 重排）
"""

from collections import namedtuple


RealmSpec = namedtuple(
    "RealmSpec",
    "id label key unified activity always_on configured_check activity_order",
)

#: 每条出口一行；顺序即对外展示/选项顺序。
#: configured_check 是 wb_settings 里判断「该出口已配置」的函数名，空串表示
#: 不需要配置（intl/cn 永远可选）；activity_order 只在 activity=True 时有意义，
#: 用来保持活动历史旧 tuple 的 cn,intl,quwork 顺序不变。
REALM_SPECS = (
    RealmSpec("intl", "国际版", True, True, True, True, "", 1),
    RealmSpec("cn", "国内版", True, True, True, True, "", 0),
    RealmSpec("codearts", "CodeArts", True, True, False, False,
              "codearts_configured", 0),
    RealmSpec("raccoon", "小浣熊", True, True, False, False,
              "raccoon_configured", 0),
    RealmSpec("quwork", "QuWork", True, True, True, False,
              "quwork_configured", 2),
    RealmSpec("phanthy", "Phanthy", True, True, True, False,
              "phanthy_configured", 3),
)

REALM_META = {spec.id: spec for spec in REALM_SPECS}

#: 网关可选出口（顺序固定）。
REALMS = tuple(spec.id for spec in REALM_SPECS)

#: API Key 的 realm 字段可取值（"" 表示未绑定，跟随默认出口）。
KEY_REALMS = ("",) + tuple(spec.id for spec in REALM_SPECS if spec.key)

#: 统一模型表里允许出现的出口键。
UNIFIED_REALMS = frozenset(spec.id for spec in REALM_SPECS if spec.unified)

#: 活动历史允许的出口（顺序保持旧值，不随 REALMS 变化）。
ACTIVITY_REALMS = tuple(sorted(
    (spec.id for spec in REALM_SPECS if spec.activity),
    key=lambda realm: REALM_META[realm].activity_order,
))

#: 带 "all" 的查询/工具枚举（保持旧对外顺序 cn,intl,...，不随 REALMS 重排）。
SCOPE_REALMS = (("cn", "intl")
                + tuple(r for r in REALMS if r not in ("cn", "intl"))
                + ("all",))

#: 无需配置即可选的出口与其他出口的配置判定函数名。
ALWAYS_ON_REALMS = tuple(spec.id for spec in REALM_SPECS if spec.always_on)
CONFIGURED_REALMS = tuple(
    spec.id for spec in REALM_SPECS if spec.configured_check)


def get(realm):
    """按 realm 取元数据；未知或非字符串返回 None。"""
    if not isinstance(realm, str):
        return None
    return REALM_META.get(realm)


def is_realm(realm):
    """是否登记过的出口标识（不含 ""）。"""
    return get(realm) is not None


def requires_config(realm):
    """该出口是否必须配置启用后才能选中（intl/cn 固定为 False）。"""
    spec = get(realm)
    return bool(spec is not None and not spec.always_on and spec.configured_check)
