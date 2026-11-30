"""检索即鉴权（FR-11）：角色 → 可见范围。

为什么放在 `rag/` 而不是 `services/`
------------------------------------
依赖方向是 routers → services → agents/rag → config。检索节点与工具层只允许往下依赖，
如果它们 import services 就形成反向依赖。权限过滤发生在检索入口，天然属于 rag 层。

两层约束，语义不同
------------------
1. **分类/机型**（本模块）：这个角色能不能「看见」这类文档；
2. **知识包/设备指纹**（packaging）：这台机器装的内容对不对。
前者是"看得见看不见"，后者是"装得对不对"，不要混在一起。

默认与失败方向
--------------
- 请求头没带角色（内部调用、脚本、计划生成）→ 用配置里的 `default_role`；
- 请求头带了未知角色 → **按最受限角色处理**（fail-safe），并记一条 warning；
- 配置读不到 → 视为"不限制"，但要打日志——宁可开发期能用，也不能让线上因为一个
  yaml 读失败而全员查不到东西（真正的准入在部署侧）。

角色可通过 ContextVar 传给检索/工具层
--------------------------------------
`build_filters()` 会被检索节点、`kb_search`、`kb_search_expand` 多处调用，
逐层传参会漏。这里用 ContextVar：HTTP 层进入问答时设置一次，整条链路（含工具调用）
都能读到。测试可以直接 `set_current_role("guest")`。
"""

from __future__ import annotations

import logging
from contextvars import ContextVar, Token
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

import yaml

from ..setting import BACKEND_DIR

logger = logging.getLogger(__name__)

#: 默认权限配置文件
DEFAULT_ACCESS_PATH = BACKEND_DIR / "config" / "access.yaml"
#: 通配：表示该维度不限制
WILDCARD = "*"
#: 不可能的过滤值：用于「这个分类不在你的可见范围」时返回空结果，而不是抛错
IMPOSSIBLE = "__none__"

_current_role: ContextVar[str] = ContextVar("smka_user_role", default="")

#: 配置缓存：(路径, mtime, 解析结果)
_CACHE: tuple[str, float, dict[str, Any]] | None = None


@dataclass(frozen=True, slots=True)
class AccessScope:
    """一个角色能看见什么。"""

    role: str
    categories: tuple[str, ...]
    device_models: tuple[str, ...]
    unrestricted: bool
    #: 角色是否在配置里登记过；False 表示按最受限角色兜底
    known: bool = True

    def hint(self) -> str | None:
        """给用户看的"为什么查不到"说明；不限制时返回 None。"""

        if self.unrestricted:
            return None
        parts: list[str] = []
        if self.categories != (WILDCARD,):
            parts.append(f"文档分类：{'、'.join(self.categories) or '无'}")
        if self.device_models:
            parts.append(f"设备型号：{'、'.join(self.device_models)}")
        detail = "；".join(parts) or "无"
        return (
            f"当前身份（{self.role}）的可见范围有限（{detail}）。"
            "如果确认该资料应当可见，请联系管理员调整权限。"
        )


def _read_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 - 配置坏了不能拖垮检索
        logger.warning("权限配置解析失败（%s），本次按不限制处理：%s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """读权限配置（带 mtime 缓存：改文件不用重启）。"""

    global _CACHE
    # 允许用环境变量换配置位置：部署时不必改代码，测试也能完全隔离
    target = Path(path) if path else Path(os.environ.get("ACCESS_CONFIG_PATH") or DEFAULT_ACCESS_PATH)
    try:
        mtime = target.stat().st_mtime
    except OSError:
        return {}
    key = str(target)
    if _CACHE and _CACHE[0] == key and _CACHE[1] == mtime:
        return _CACHE[2]
    data = _read_config(target)
    _CACHE = (key, mtime, data)
    return data


def set_current_role(role: str) -> Token[str]:
    """设置本次问答的角色（由 HTTP 层调用），返回用于复原的 token。"""

    return _current_role.set((role or "").strip())


def reset_current_role(token: Token[str]) -> None:
    _current_role.reset(token)


def current_role(explicit: str = "") -> str:
    return (explicit or "").strip() or _current_role.get()


def scope_for(role: str = "", *, path: str | Path | None = None) -> AccessScope:
    """角色 → 可见范围。未知角色按最受限角色处理（fail-safe）。"""

    data = load_config(path)
    default_role = str(data.get("default_role") or "engineer")
    wanted = (role or "").strip() or default_role
    roles = data.get("roles") or {}
    entry = roles.get(wanted) if isinstance(roles, dict) else None

    known = True
    if not isinstance(entry, dict):
        if roles:
            # 配置里登记了角色表，但这个角色不在表里 → 按 guest（最受限）兜底
            known = False
            logger.warning("未知角色 %r，按最受限角色处理", wanted)
            entry = roles.get("guest") or {"categories": []}
            wanted = "guest" if roles.get("guest") else wanted
        else:
            # 没配置（开发期）→ 不限制
            return AccessScope(role=wanted, categories=(WILDCARD,), device_models=(), unrestricted=True)

    unrestricted = bool(entry.get("unrestricted"))
    raw_categories = entry.get("categories") or []
    if isinstance(raw_categories, str):
        raw_categories = [raw_categories]
    categories = tuple(str(item).strip() for item in raw_categories if str(item).strip())
    raw_devices = entry.get("device_models") or []
    if isinstance(raw_devices, str):
        raw_devices = [raw_devices]
    devices = tuple(str(item).strip() for item in raw_devices if str(item).strip())

    if WILDCARD in categories and not devices:
        unrestricted = True

    return AccessScope(
        role=wanted,
        categories=categories or (WILDCARD,),
        device_models=devices,
        unrestricted=unrestricted,
        known=known,
    )


def _existing_values(where: dict[str, Any], key: str) -> list[str] | None:
    """把已有的过滤条件读成值列表；读不出来（$eq/$in 之外）返回 None。"""

    value = where.get(key)
    if value is None:
        return None
    if isinstance(value, dict):
        if "$in" in value and isinstance(value["$in"], (list, tuple, set)):
            return [str(item) for item in value["$in"]]
        if "$eq" in value:
            return [str(value["$eq"])]
        return None
    return [str(value)]


def apply_access(where: dict[str, Any], role: str = "") -> dict[str, Any]:
    """把角色可见范围合并进检索过滤条件。

    合并规则（只能收紧，不能放宽）：
    - 分类：请求里指定了分类 → 必须落在可见分类内，否则返回不可能条件（结果为空）；
      没指定 → 收窄为 `$in 可见分类`；
    - 机型：可见机型列表非空时，与请求的机型（含「通用」）取交集，空交集同样返回空结果。

    返回新字典，不修改传入的 where。
    """

    merged = dict(where or {})
    # role 为空时取 ContextVar（HTTP 层进入问答时设置），再退回 default_role
    scope = scope_for(current_role(role))
    if scope.unrestricted:
        return merged

    # ---- 分类 ----
    if WILDCARD not in scope.categories:
        allowed = list(scope.categories)
        requested = _existing_values(merged, "category")
        if requested is None:
            merged["category"] = {"$in": allowed}
        else:
            kept = [item for item in requested if item in allowed]
            merged["category"] = {"$in": kept or [IMPOSSIBLE]}

    # ---- 机型 ----
    if scope.device_models:
        allowed_models = set(scope.device_models) | {"通用"}
        requested_models = _existing_values(merged, "device_model")
        if requested_models is None:
            merged["device_model"] = {"$in": sorted(allowed_models)}
        else:
            kept_models = [item for item in requested_models if item in allowed_models]
            merged["device_model"] = {"$in": kept_models or [IMPOSSIBLE]}

    return merged


def access_hint(role: str = "") -> str | None:
    """拒答时追加给用户看的权限说明；不限制时返回 None。"""

    scope = scope_for(current_role(role))
    return scope.hint()
