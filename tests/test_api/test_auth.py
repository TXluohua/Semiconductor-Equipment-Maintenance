"""最小登录：单元 + 接口 + 授权 + 归属。

覆盖：
    1. 密码哈希/校验（不存明文、错密码失败）
    2. Cookie 签名：篡改/过期/换密钥都失效
    3. 登录 → /auth/me → 退出
    4. 未登录访问受保护接口 → 401
    5. 工程师调管理员接口 → 403
    6. 会话归属：A 看不到 B 的会话
"""

from __future__ import annotations

import asyncio
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import db  # noqa: E402
from backend.main import create_app  # noqa: E402
from backend.security.auth import (  # noqa: E402
    create_token,
    hash_password,
    parse_token,
    verify_password,
)
from backend.security.users import create_user  # noqa: E402
from backend.setting import get_settings  # noqa: E402


# --------------------------------------------------------------------------- #
# 1/2. 纯函数
# --------------------------------------------------------------------------- #


def test_password_hash_is_salted_and_verifiable():
    encoded = hash_password("S3cret!")
    assert "S3cret!" not in encoded
    assert encoded.startswith("pbkdf2_sha256$")
    assert verify_password("S3cret!", encoded) is True
    assert verify_password("wrong", encoded) is False
    assert hash_password("S3cret!") != encoded, "每次哈希应使用新盐"


def test_token_roundtrip_and_tamper():
    settings = get_settings()
    token = create_token(7, "alice", "admin", settings=settings)
    payload = parse_token(token, settings=settings)
    assert payload and payload["uid"] == 7 and payload["r"] == "admin"

    body, signature = token.split(".")
    tampered = body[:-2] + ("AA" if body[-2:] != "AA" else "BB") + "." + signature
    assert parse_token(tampered, settings=settings) is None
    assert parse_token(token + "x", settings=settings) is None
    assert parse_token("not-a-token", settings=settings) is None


def test_token_expired(monkeypatch):
    settings = get_settings()
    token = create_token(1, "bob", "engineer", settings=settings, ttl_hours=0)
    assert parse_token(token, settings=settings) is not None

    real_time = time.time
    monkeypatch.setattr("backend.security.auth.time.time", lambda: real_time() + 3600)
    assert parse_token(token, settings=settings) is None


# --------------------------------------------------------------------------- #
# 3/4/5. 接口
# --------------------------------------------------------------------------- #


@pytest.fixture()
def client() -> TestClient:
    asyncio.run(db.init_db())
    return TestClient(create_app())


def _make_user(role: str = "engineer") -> tuple[str, str]:
    username = f"t_{role}_{uuid.uuid4().hex[:8]}"
    password = "Passw0rd!"
    asyncio.run(create_user(username, password, role=role))
    return username, password


def _cleanup_users(*names: str) -> None:
    async def run() -> None:
        async with db.session_scope() as session:
            for name in names:
                from sqlalchemy import select

                row = (
                    await session.execute(select(db.User).where(db.User.username == name))
                ).scalars().first()
                if row is not None:
                    await session.delete(row)

    asyncio.run(run())


def test_login_me_logout(client: TestClient):
    username, password = _make_user("engineer")
    try:
        bad = client.post("/api/auth/login", json={"username": username, "password": "nope"})
        assert bad.status_code == 401
        assert bad.json()["code"] == "INVALID_CREDENTIALS"

        ok = client.post("/api/auth/login", json={"username": username, "password": password})
        assert ok.status_code == 200
        assert ok.json()["username"] == username
        assert "smka_session" in client.cookies or "smka_session" in ok.cookies

        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["role"] == "engineer"

        assert client.post("/api/auth/logout").status_code == 204
        client.cookies.clear()
        # 单测环境默认 AUTH_ENFORCE=false（匿名可用），这里显式打开验证"退出即未登录"
        settings = get_settings()
        settings.auth_enforce = True
        try:
            assert client.get("/api/auth/me").status_code == 401
        finally:
            settings.auth_enforce = False
    finally:
        _cleanup_users(username)


def test_anonymous_is_rejected_when_enforced(client: TestClient):
    settings = get_settings()
    settings.auth_enforce = True
    try:
        client.cookies.clear()
        response = client.get("/api/chat/sessions")
        assert response.status_code == 401
        assert response.json()["code"] == "UNAUTHORIZED"
    finally:
        settings.auth_enforce = False


def test_engineer_cannot_call_admin_endpoint(client: TestClient):
    username, password = _make_user("engineer")
    try:
        client.post("/api/auth/login", json={"username": username, "password": password})
        response = client.post(
            "/api/admin/package/rollback", json={"version": "2026.12.1", "operator": ""}
        )
        assert response.status_code == 403
        assert response.json()["code"] == "PERMISSION_DENIED"
    finally:
        _cleanup_users(username)
        client.cookies.clear()


# --------------------------------------------------------------------------- #
# 6. 会话归属
# --------------------------------------------------------------------------- #


def test_sessions_are_scoped_to_owner(client: TestClient):
    from backend.services import chat_service

    owner, other = 900_001, 900_002
    sid_a = f"own_{uuid.uuid4().hex[:8]}"
    sid_b = f"own_{uuid.uuid4().hex[:8]}"

    async def seed() -> None:
        async with db.session_scope() as session:
            session.add(db.SessionMap(session_id=sid_a, thread_id=f"t_{sid_a}", title="A 的会话", user_id=owner))
            session.add(db.SessionMap(session_id=sid_b, thread_id=f"t_{sid_b}", title="B 的会话", user_id=other))

    async def cleanup() -> None:
        async with db.session_scope() as session:
            for sid in (sid_a, sid_b):
                row = await session.get(db.SessionMap, sid)
                if row is not None:
                    await session.delete(row)

    asyncio.run(seed())
    try:
        items, _total = asyncio.run(
            chat_service.list_sessions(limit=50, offset=0, user_pk=owner)
        )
        ids = {item.session_id for item in items}
        assert sid_a in ids and sid_b not in ids

        found = asyncio.run(
            chat_service.list_messages(sid_b, limit=10, offset=0, user_pk=owner)
        )
        assert found is None, "别人的会话应表现为不存在"
    finally:
        asyncio.run(cleanup())

def test_order_creation_requires_admin(client: TestClient):
    """普通工程师不能建采购单（只有管理员/子系统管理员可以申购）。"""

    engineer = client.post(
        "/api/parts/orders", json={"items": []}, headers={"X-User-Role": "engineer"}
    )
    assert engineer.status_code == 403
    assert engineer.json()["code"] == "PERMISSION_DENIED"

    admin = client.post(
        "/api/parts/orders", json={"items": []}, headers={"X-User-Role": "admin"}
    )
    assert admin.status_code == 200

def test_user_management_requires_admin(client: TestClient):
    """账号管理只有管理员能看/建；工程师 403。"""

    engineer = client.get("/api/admin/users", headers={"X-User-Role": "engineer"})
    assert engineer.status_code == 403

    admin = client.get("/api/admin/users", headers={"X-User-Role": "admin"})
    assert admin.status_code == 200
    assert "items" in admin.json()

    created = client.post(
        "/api/admin/users",
        json={"username": f"t_ui_{uuid.uuid4().hex[:6]}", "password": "Passw0rd!", "role": "engineer"},
        headers={"X-User-Role": "admin"},
    )
    assert created.status_code == 201
    assert created.json()["role"] == "engineer"

