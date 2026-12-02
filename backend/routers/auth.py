"""登录接口：最小闭环（登录 / 当前用户 / 退出）。

不做注册与找回密码：账号由 `scripts/create_user.py` 或首次启动的
`BOOTSTRAP_ADMIN_PASSWORD` 创建。理由：这是交付给客户的私有化系统，
开放注册只会把攻击面带进来。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import db
from ..security.auth import AuthUser, create_token, password_fingerprint, verify_password
from ..setting import get_settings
from . import ApiError, get_current_user, require_user

router = APIRouter(tags=["登录"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class UserInfo(BaseModel):
    user_id: int
    username: str
    role: str


def _to_info(user: AuthUser) -> UserInfo:
    return UserInfo(user_id=user.user_id, username=user.username, role=user.role)


@router.post("/auth/login", summary="登录")
async def login(payload: LoginRequest, response: Response) -> dict[str, Any]:
    """校验账号密码，签发 HttpOnly Cookie。"""

    settings = get_settings()
    if not db.is_available():
        raise ApiError(503, "DB_UNAVAILABLE", "数据库不可用，暂时无法登录")

    async with db.session_scope() as session:
        row = (
            await session.execute(select(db.User).where(db.User.username == payload.username.strip()))
        ).scalars().first()
        if row is None or not row.enabled or not verify_password(payload.password, row.password_hash):
            # 不区分"用户不存在 / 密码错误"，避免账号枚举
            raise ApiError(401, "INVALID_CREDENTIALS", "用户名或密码错误")

        token = create_token(
            row.id,
            row.username,
            row.role,
            fingerprint=password_fingerprint(row.password_hash),
            settings=settings,
        )
        info = {"user_id": row.id, "username": row.username, "role": row.role}

    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token,
        max_age=settings.auth_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.auth_cookie_secure,
        path="/",
    )
    return {**info, "expires_in": settings.auth_ttl_hours * 3600}


@router.get("/auth/me", summary="当前登录用户")
async def me(user: AuthUser = Depends(require_user)) -> dict[str, Any]:
    settings = get_settings()
    return {
        "user_id": user.user_id,
        "username": user.username,
        "role": user.role,
        "auth_enforced": settings.auth_enforce,
        "system_role": settings.system_role,
        "enable_training": settings.enable_training,
    }


@router.post(
    "/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="退出登录",
)
async def logout() -> Response:
    settings = get_settings()
    out = Response(status_code=status.HTTP_204_NO_CONTENT)
    out.delete_cookie(settings.auth_cookie_name, path="/")
    return out
