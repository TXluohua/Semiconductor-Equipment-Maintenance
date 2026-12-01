"""在线/离线源同步：从「发布源」拉取最新知识包。

发布源可以是一个目录，也可以是 HTTP 站点，只要提供同一份 `latest.json`：

    {"schema_version": "1.0",
     "latest": {"version": "2026.12.1",
                "file": "pkg-xxxx.zip",
                "sha256": "…",
                "notes": "可选"}}

设计约束
--------
1. **只装更新的版本**：版本号相等或更旧默认跳过（`--force` 才覆盖），
   避免把客户机降级成一个更旧的包；
2. **先校验再安装**：下载后先比 sha256，再走 `install_package` 的签名与文件哈希校验；
   两道都过才落盘；
3. **不引入常连**：脚本是"拉一次"，不是后台守护；Fab 里由运维在维护窗口执行。
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from .installer import install_package, package_status
from .model import PackageError, sha256_file, version_key
from ..setting import Settings, get_settings

INDEX_NAME = "latest.json"


def _read_source(source: str, name: str) -> bytes:
    """从目录或 URL 读取一个文件。"""

    if source.startswith(("http://", "https://")):
        url = source.rstrip("/") + "/" + name
        with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 - 受控发布源
            return response.read()
    path = Path(source) / name
    if not path.is_file():
        raise PackageError("SYNC_SOURCE_INVALID", f"发布源缺少 {name}：{path}")
    return path.read_bytes()


def _write_temp(data: bytes, suffix: str = ".zip") -> Path:
    handle = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    handle.write(data)
    handle.close()
    return Path(handle.name)


def fetch_index(source: str) -> dict[str, Any]:
    """读取发布源的 latest.json 并做基本校验。"""

    raw = _read_source(source, INDEX_NAME)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageError("SYNC_INVALID_INDEX", f"latest.json 解析失败：{exc}") from exc
    latest = data.get("latest") or {}
    for key in ("version", "file", "sha256"):
        if not str(latest.get(key) or "").strip():
            raise PackageError("SYNC_INVALID_INDEX", f"latest.json 缺少字段：{key}")
    return latest


def _current_version(settings: Settings) -> str:
    status = package_status(settings)
    binding = status.get("binding") or {}
    return str((binding.get("active") or {}).get("version") or "")


async def sync_package_async(
    source: str,
    *,
    activate: bool = True,
    force: bool = False,
    operator: str = "",
    settings: Settings | None = None,
) -> dict[str, Any]:
    """从发布源同步最新包。

    返回 {"status": "up_to_date" | "installed", ...}
    """

    settings = settings or get_settings()
    latest = fetch_index(source)
    target_version = str(latest["version"])
    current = _current_version(settings)

    if not force and current and version_key(target_version) <= version_key(current):
        return {
            "status": "up_to_date",
            "current_version": current,
            "source_version": target_version,
            "file": latest["file"],
        }

    payload = _read_source(source, str(latest["file"]))
    temp_path = _write_temp(payload)
    try:
        digest = sha256_file(temp_path)
        if digest != str(latest["sha256"]).lower():
            raise PackageError(
                "SYNC_HASH_MISMATCH",
                f"下载包哈希不符：期望 {str(latest['sha256'])[:12]}…，实际 {digest[:12]}…",
            )
        outcome = await install_package(
            temp_path,
            activate=activate,
            operator=operator or "sync",
            settings=settings,
        )
    finally:
        temp_path.unlink(missing_ok=True)

    return {
        "status": "installed",
        "previous_version": current,
        "version": outcome.get("version"),
        "package_id": outcome.get("package_id"),
        "chunks": outcome.get("chunks"),
        "activated": outcome.get("activated", False),
        "notes": latest.get("notes", ""),
    }


def sync_package(
    source: str,
    *,
    activate: bool = True,
    force: bool = False,
    operator: str = "",
    settings: Settings | None = None,
) -> dict[str, Any]:
    """同步版本（同步入口，供 CLI 使用；事件循环内请用 sync_package_async）。"""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(
            sync_package_async(
                source, activate=activate, force=force, operator=operator, settings=settings
            )
        )
    raise RuntimeError("当前已在事件循环中，请改用 sync_package_async()")
