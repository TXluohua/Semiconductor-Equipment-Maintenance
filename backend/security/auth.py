"""最小登录：密码哈希、签名 Cookie、身份依赖。

设计取舍（"基础可交互"，不做成品）
----------------------------------
- **不用 JWT 库**：一个 HMAC 签名的 Cookie 就够，少一个依赖；
- **不做会话表**：Cookie 里带用户 id + 过期时间 + 密码指纹，改密即失效；
- **不做注册/找回**：账号由 `scripts/create_user.py` 创建，避免把开放注册带进生产；
- **可回退**：`AUTH_ENFORCE=false` 时退回请求头身份（联调/旧客户端），
  生产默认 true。

安全边界
--------
- 密码用 PBKDF2-HMAC-SHA256（迭代 20 万），不存明文；
- Cookie 带 `HttpOnly` + `SameSite=Lax`；HTTPS 部署时再开 `Secure`；
- 签名密钥优先取 `AUTH_SECRET`，没有则首次生成并落盘到 `data/auth_secret`（0600）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..setting import Settings, get_settings

#: PBKDF2 迭代次数（20 万，单次校验 ~50ms，够用且不至于拖慢登录）
ITERATIONS = 200_000
_ALGO = "pbkdf2_sha256"
#: Cookie 里允许的最大长度（防超长头）
_MAX_TOKEN_LEN = 2048


@dataclass(frozen=True, slots=True)
class AuthUser:
    """当前登录用户（只带必要字段，不把密码哈希传出去）。"""

    user_id: int
    username: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


# --------------------------------------------------------------------------- #
# 密码
# --------------------------------------------------------------------------- #


def hash_password(password: str, *, salt: str | None = None) -> str:
    if not password:
        raise ValueError("密码不能为空")
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), ITERATIONS)
    return f"{_ALGO}${ITERATIONS}${salt}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iterations, salt, expected = encoded.split("$", 3)
    except ValueError:
        return False
    if algo != _ALGO:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations))
    return hmac.compare_digest(digest.hex(), expected)


def password_fingerprint(encoded: str) -> str:
    """密码指纹：改密后旧 Cookie 立即失效（不需要会话表）。"""

    return hashlib.sha256(encoded.encode()).hexdigest()[:16]


# --------------------------------------------------------------------------- #
# 签名 Cookie
# --------------------------------------------------------------------------- #


def _secret(settings: Settings) -> bytes:
    explicit = (settings.auth_secret or "").strip()
    if explicit:
        return explicit.encode()
    path = Path(settings.data_dir) / "auth_secret"
    if path.is_file():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_bytes(32)
    path.write_bytes(value)
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - Windows
        pass
    return value


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_token(
    user_id: int,
    username: str,
    role: str,
    *,
    fingerprint: str = "",
    settings: Settings | None = None,
    ttl_hours: int | None = None,
) -> str:
    settings = settings or get_settings()
    ttl = int(ttl_hours if ttl_hours is not None else settings.auth_ttl_hours)
    payload = {
        "uid": int(user_id),
        "u": username,
        "r": role,
        "fp": fingerprint,
        "exp": int(time.time()) + max(60, ttl * 3600),
    }
    body = _b64encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    signature = _b64encode(hmac.new(_secret(settings), body.encode(), hashlib.sha256).digest())
    return f"{body}.{signature}"


def parse_token(token: str, *, settings: Settings | None = None) -> dict[str, Any] | None:
    """验签并解出 payload；无效/过期返回 None。"""

    if not token or len(token) > _MAX_TOKEN_LEN or token.count(".") != 1:
        return None
    settings = settings or get_settings()
    body, signature = token.split(".", 1)
    expected = _b64encode(hmac.new(_secret(settings), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(_b64decode(body).decode("utf-8"))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(payload.get("exp") or 0) <= int(time.time()):
        return None
    return payload


def user_from_payload(payload: dict[str, Any] | None) -> AuthUser | None:
    if not payload:
        return None
    try:
        return AuthUser(
            user_id=int(payload["uid"]),
            username=str(payload.get("u") or ""),
            role=str(payload.get("r") or "engineer"),
        )
    except (KeyError, TypeError, ValueError):
        return None
