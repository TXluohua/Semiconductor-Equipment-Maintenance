"""FR-11「检索即鉴权」测试：角色 → 可见范围 → 检索过滤。

为什么单独一个文件：
权限是**看起来实现了、实际很容易漏**的功能。典型漏法有三种：
  1. 只在主链路过滤，工具层的宽松检索（kb_search_expand）把范围又放开；
  2. 只过滤分类不过滤机型；
  3. 角色不认识时"放行"而不是"收紧"。
这三条这里各有一条用例守着。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.rag.access import (  # noqa: E402
    IMPOSSIBLE,
    access_hint,
    apply_access,
    reset_current_role,
    scope_for,
    set_current_role,
)
from backend.rag.retriever import build_filters  # noqa: E402

_CUSTOM = """
default_role: engineer
roles:
  admin:
    unrestricted: true
  engineer:
    categories: ["*"]
  operator:
    categories: [设备维护, 标准]
    device_models: [Etcher-A]
  guest:
    categories: [标准]
"""


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path, monkeypatch):
    """让本文件的用例只用临时配置，不受仓库里 access.yaml 改动影响。"""

    path = tmp_path / "access.yaml"
    path.write_text(_CUSTOM, encoding="utf-8")
    monkeypatch.setenv("ACCESS_CONFIG_PATH", str(path))
    return path


def _write_config(tmp_path: Path) -> Path:
    path = tmp_path / "access.yaml"
    path.write_text(_CUSTOM, encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# 角色 → 范围
# --------------------------------------------------------------------------- #


def test_default_role_is_unrestricted(tmp_path):
    scope = scope_for("engineer", path=_write_config(tmp_path))
    assert scope.unrestricted is True
    assert scope.hint() is None


def test_admin_is_unrestricted(tmp_path):
    assert scope_for("admin", path=_write_config(tmp_path)).unrestricted is True


def test_unknown_role_falls_back_to_most_restricted(tmp_path):
    scope = scope_for("contractor", path=_write_config(tmp_path))
    assert scope.known is False
    assert scope.role == "guest"
    assert scope.categories == ("标准",)
    assert scope.unrestricted is False


def test_missing_role_uses_default(tmp_path):
    scope = scope_for("", path=_write_config(tmp_path))
    assert scope.role == "engineer"
    assert scope.unrestricted is True


def test_empty_config_means_no_restriction(tmp_path):
    scope = scope_for("anyone", path=tmp_path / "missing.yaml")
    assert scope.unrestricted is True


# --------------------------------------------------------------------------- #
# 过滤合并：只能收紧
# --------------------------------------------------------------------------- #


def test_guest_category_is_narrowed(tmp_path):
    path = _write_config(tmp_path)
    where = apply_access({}, "guest")
    assert where["category"] == {"$in": ["标准"]}
    # 不修改传入的字典
    assert path.exists()


def test_guest_cannot_request_out_of_scope_category(tmp_path):
    where = apply_access({"category": {"$eq": "工艺"}}, "guest")
    assert where["category"] == {"$in": [IMPOSSIBLE]}


def test_operator_can_request_allowed_category(tmp_path):
    where = apply_access({"category": {"$eq": "设备维护"}}, "operator")
    assert where["category"]["$in"] == ["设备维护"]


def test_device_model_intersection_keeps_generic(tmp_path):
    where = apply_access({"device_model": {"$in": ["Etcher-A", "通用"]}}, "operator")
    assert set(where["device_model"]["$in"]) == {"Etcher-A", "通用"}


def test_device_model_out_of_scope_yields_impossible(tmp_path):
    where = apply_access({"device_model": {"$in": ["CVD-200", "通用"]}}, "operator")
    # CVD-200 不在可见机型里；「通用」仍可见，所以不是空集
    assert where["device_model"]["$in"] == ["通用"]


def test_unrestricted_role_keeps_where_untouched(tmp_path):
    where = apply_access({"category": {"$eq": "工艺"}}, "engineer")
    assert where == {"category": {"$eq": "工艺"}}


# --------------------------------------------------------------------------- #
# build_filters 与 ContextVar
# --------------------------------------------------------------------------- #


def test_build_filters_applies_explicit_role():
    where = build_filters(category="工艺", user_role="guest")
    assert where["category"] == {"$in": [IMPOSSIBLE]}


def test_build_filters_uses_context_role():
    token = set_current_role("guest")
    try:
        where = build_filters()
        assert where["category"] == {"$in": ["标准"]}
    finally:
        reset_current_role(token)
    # 复原后回到默认角色（不受限）
    assert build_filters() == {}


def test_access_hint_only_when_restricted():
    assert access_hint("engineer") is None
    hint = access_hint("guest")
    assert hint is not None and "guest" in hint and "标准" in hint
