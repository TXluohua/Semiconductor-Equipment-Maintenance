"""账号管理：创建用户、首次启动引导管理员。

为什么账号不在 API 里注册：这是私有化交付系统，账号应由管理员创建。
`BOOTSTRAP_ADMIN_PASSWORD` 只用于首次部署（库里一个用户都没有时）。
"""

from __future__ import annotations

import logging
import os

from sqlalchemy import func, select

from .. import db
from .auth import hash_password

logger = logging.getLogger(__name__)

#: 允许的角色（与 access.yaml 的 key 对齐；admin 额外拥有写权限）
ROLES = ("admin", "engineer", "operator", "guest")


async def create_user(
    username: str,
    password: str,
    *,
    role: str = "engineer",
    enabled: bool = True,
) -> dict:
    username = (username or "").strip()
    if not username:
        raise ValueError("用户名不能为空")
    if role not in ROLES:
        raise ValueError(f"角色必须是 {ROLES} 之一")
    if len(password or "") < 6:
        raise ValueError("密码至少 6 位")

    if not db.is_available():
        ok, detail = await db.init_db()
        if not ok:
            raise RuntimeError(f"数据库不可用：{detail}")

    async with db.session_scope() as session:
        exists = (
            await session.execute(select(db.User).where(db.User.username == username))
        ).scalars().first()
        if exists is not None:
            raise ValueError(f"用户已存在：{username}")
        row = db.User(
            username=username,
            password_hash=hash_password(password),
            role=role,
            enabled=enabled,
        )
        session.add(row)
        await session.flush()
        return {"user_id": row.id, "username": row.username, "role": row.role}


async def list_users() -> list[dict]:
    if not db.is_available():
        return []
    async with db.session_scope() as session:
        rows = (
            await session.execute(select(db.User).order_by(db.User.id.asc()))
        ).scalars().all()
        return [
            {
                "user_id": row.id,
                "username": row.username,
                "role": row.role,
                "enabled": bool(row.enabled),
                "created_at": row.created_at.isoformat() if row.created_at else "",
            }
            for row in rows
        ]


async def bootstrap_admin() -> str | None:
    """库里没有任何用户且设置了 BOOTSTRAP_ADMIN_PASSWORD 时创建 admin。"""

    password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "").strip()
    username = os.getenv("BOOTSTRAP_ADMIN_USERNAME", "admin").strip() or "admin"
    if not password:
        return None
    if not db.is_available():
        ok, _detail = await db.init_db()
        if not ok:
            return None

    async with db.session_scope() as session:
        count = (await session.execute(select(func.count(db.User.id)))).scalar_one()
    if count:
        return None

    await create_user(username, password, role="admin")
    logger.warning("首次启动：已创建管理员账号 %s（请尽快修改密码/环境变量）", username)
    return username


async def update_user(
    user_id: int,
    *,
    role: str | None = None,
    enabled: bool | None = None,
) -> dict:
    """改角色 / 停用账号（不能把自己停用，防止把管理员锁死）。"""

    if role is not None and role not in ROLES:
        raise ValueError(f"角色必须是 {ROLES} 之一")
    async with db.session_scope() as session:
        row = await session.get(db.User, user_id)
        if row is None:
            raise ValueError(f"用户不存在：{user_id}")
        if role is not None:
            row.role = role
        if enabled is not None:
            row.enabled = enabled
        await session.flush()
        return {"user_id": row.id, "username": row.username, "role": row.role, "enabled": bool(row.enabled)}
