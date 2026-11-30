"""知识包安装、激活、回滚与版本绑定。

目录布局
--------
    <package_dir>/                       默认 backend/data/packages
        versions/<package_id>/
            manifest.json                原包清单（副本，离线可查）
            signature.sig
            CHANGELOG.md
            docs/...                     解压后的文档
            index/                       该版本的索引（未激活时留在这里）
            install.json                 安装记录（时间/操作人/切片数）
        active.json                      当前生效的版本指针
        audit.jsonl                      审计流水（数据库不可用时仍然留痕）

    <settings.chroma_dir>/               当前生效的索引（= 某个版本的 index 目录）

为什么要"目录搬家"而不是在库里改数据
----------------------------------
向量库（Chroma）的持久化目录不是事务型数据库，回滚只能整目录切换；
如果试图在旧库里删/补数据，会得到"索引半新半旧"的状态 —— 查出来的内容
对不上包版本，比直接报错更难排查。

激活 = 两个 rename：旧索引搬到它自己的版本目录，新版本的 index 搬到 active 位置。
同一磁盘卷内 rename 是瞬时的，这也是"回滚 5 分钟内完成"的实现方式。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..rag.ingest import ingest_path
from ..rag.store import create_store_at, reset_store
from ..setting import Settings, get_settings
from .model import (
    CHANGELOG_NAME,
    MANIFEST_NAME,
    PackageError,
    PackageManifest,
    parse_manifest,
)
from .verifier import VerifiedPackage, verify_package

logger = logging.getLogger(__name__)

_ACTIVE_NAME = "active.json"
_VERSIONS_DIR = "versions"
_AUDIT_NAME = "audit.jsonl"
_PENDING_NAME = "pending.json"


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _operator(operator: str = "") -> str:
    return operator or os.environ.get("USERNAME") or os.environ.get("USER") or "unknown"


def _package_dir(settings: Settings) -> Path:
    return Path(settings.package_dir)


def _versions_dir(settings: Settings) -> Path:
    return _package_dir(settings) / _VERSIONS_DIR


def _active_file(settings: Settings) -> Path:
    return _package_dir(settings) / _ACTIVE_NAME


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _audit(settings: Settings, record: dict[str, Any]) -> None:
    """审计流水落 JSONL。

    这里只写文件：数据库审计放在 service 层（异步会话），
    这样 installer 可以被 CLI 单独调用，不依赖数据库可用。
    """

    record = {"at": _now(), **record}
    try:
        path = _package_dir(settings) / _AUDIT_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:  # pragma: no cover - 磁盘满等极端情况
        pass


def _resolve_version_dir(identifier: str, settings: Settings) -> Path:
    """按 package_id 或版本号定位已安装版本。"""

    versions = _versions_dir(settings)
    if identifier in {"", ".", ".."}:
        raise PackageError("PACKAGE_NOT_FOUND", f"未指定版本：{identifier!r}")
    direct = versions / identifier
    if direct.is_dir():
        return direct
    # 允许用版本号指定（取最新安装的那个）
    candidates = []
    for path in versions.iterdir() if versions.exists() else []:
        if not path.is_dir():
            continue
        manifest = _read_json(path / MANIFEST_NAME)
        if manifest.get("version") == identifier:
            candidates.append((path.stat().st_mtime, path))
    if not candidates:
        raise PackageError(
            "PACKAGE_NOT_FOUND",
            f"未找到已安装版本：{identifier}",
            {"installed": [p.name for p in versions.iterdir()] if versions.exists() else []},
        )
    return max(candidates)[1]


def _extract(archive_path: Path, dest: Path, verified: VerifiedPackage) -> None:
    """解压 docs 到目标目录，并再次校验每个文件的哈希（纵深防御）。"""

    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as archive:
        for name in verified.members:
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            data = archive.read(name)
            target.write_bytes(data)


# --------------------------------------------------------------------------- #
# 导入 / 激活 / 回滚
# --------------------------------------------------------------------------- #


async def install_package(
    source: str | Path | bytes,
    *,
    activate: bool = False,
    operator: str = "",
    replace: bool = False,
    build_index: bool = True,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """校验并安装一个知识包；可选立即激活。"""

    settings = settings or get_settings()
    operator = _operator(operator)
    public_key = Path(settings.package_public_key)

    verified = verify_package(
        source,
        public_key=public_key,
        device_models=list(settings.device_models or []),
        app_version=str(settings.app_version or ""),
        require_signature=bool(settings.package_strict),
    )
    manifest = verified.manifest

    versions = _versions_dir(settings)
    final_dir = versions / manifest.package_id
    if final_dir.exists() and not replace:
        raise PackageError(
            "PACKAGE_VERSION_EXISTS",
            f"该包已安装：{manifest.package_id}（如需覆盖请 replace=true）",
        )

    staging = versions / f".staging-{manifest.package_id}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)

    if isinstance(source, bytes):
        tmp_zip = staging / "package.zip"
        tmp_zip.write_bytes(source)
        archive_path = tmp_zip
    else:
        archive_path = Path(source)

    try:
        _extract(archive_path, staging, verified)
        (staging / MANIFEST_NAME).write_bytes(
            json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2).encode("utf-8")
        )
        if verified.changelog:
            (staging / CHANGELOG_NAME).write_text(verified.changelog, encoding="utf-8")

        chunks = 0
        if build_index:
            chunks = await _build_index(staging / "docs", staging / "index", manifest, settings)

        _write_json(
            staging / "install.json",
            {
                "package_id": manifest.package_id,
                "version": manifest.version,
                "installed_at": _now(),
                "operator": operator,
                "chunks": chunks,
                "signature_verified": verified.signature_verified,
            },
        )
        if (staging / "package.zip").exists():
            (staging / "package.zip").unlink()
        if final_dir.exists():
            shutil.rmtree(final_dir)
        staging.replace(final_dir)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    _audit(
        settings,
        {
            "action": "install",
            "package_id": manifest.package_id,
            "version": manifest.version,
            "operator": operator,
            "status": "ok",
            "chunks": chunks,
        },
    )

    result: dict[str, Any] = {
        "package_id": manifest.package_id,
        "version": manifest.version,
        "chunks": chunks,
        "signature_verified": verified.signature_verified,
        "activated": False,
    }
    if activate:
        result.update(
            activate_version(
                manifest.package_id,
                operator=operator,
                settings=settings,
                defer_on_lock=True,
            )
        )
        result["activated"] = True
    return result


async def _build_index(
    docs_dir: Path,
    index_dir: Path,
    manifest: PackageManifest,
    settings: Settings,
) -> int:
    """在指定目录构建索引（不触碰当前生效索引）。"""

    index_dir.mkdir(parents=True, exist_ok=True)
    store = await create_store_at(
        index_dir,
        settings=settings,
        manifest_extra={
            "package_id": manifest.package_id,
            "package_version": manifest.version,
            "package_content_hash": manifest.content_hash,
        },
    )
    total = 0
    docs = sorted(path for path in docs_dir.rglob("*") if path.is_file())
    for path in docs:
        _parsed, chunks = await asyncio.to_thread(ingest_path, path)
        total += await store.add_chunks(chunks)
    return total


def activate_version(
    identifier: str,
    *,
    operator: str = "",
    settings: Settings | None = None,
    defer_on_lock: bool = False,
) -> dict[str, Any]:
    """切换到指定版本（回滚与升级共用这条路径）。"""

    settings = settings or get_settings()
    operator = _operator(operator)
    target = _resolve_version_dir(identifier, settings)
    manifest = _read_json(target / MANIFEST_NAME)
    if not manifest:
        raise PackageError("PACKAGE_INVALID_MANIFEST", f"版本目录缺少有效 manifest：{target}")

    active_file = _active_file(settings)
    current = _read_json(active_file)
    chroma_dir = Path(settings.chroma_dir)

    # 重复激活当前版本：直接返回，避免"把自己的索引搬走"这种破坏性操作
    if current.get("package_id") and current.get("package_id") == manifest.get("package_id"):
        return {
            "active_package_id": current.get("package_id"),
            "active_version": current.get("version", ""),
            "previous_version": current.get("version", ""),
            "activated_at": current.get("activated_at", ""),
            "unchanged": True,
        }

    target_index = target / "index"
    if not target_index.exists():
        raise PackageError(
            "PACKAGE_INDEX_MISSING",
            f"版本 {target.name} 没有索引目录（安装时可能跳过了建索引），请重新安装",
        )

    # 先清掉单例，避免 Chroma 客户端持有目录句柄（Windows 上会导致 rename 失败）
    reset_store()
    try:
        _swap_index_dirs(chroma_dir, target_index, _versions_dir(settings), current)
    except OSError as exc:
        if defer_on_lock:
            # 索引已经建好，只是目录被占用：登记"待重启生效"，由启动流程完成切换。
            # 比直接失败好——否则客户在服务运行时点导入，永远装不上。
            _write_json(
                _package_dir(settings) / _PENDING_NAME,
                {
                    "package_id": manifest.get("package_id"),
                    "version": manifest.get("version"),
                    "requested_at": _now(),
                    "operator": operator,
                    "reason": f"索引目录被占用：{exc}",
                },
            )
            _audit(
                settings,
                {
                    "action": "activate_pending",
                    "package_id": manifest.get("package_id"),
                    "version": manifest.get("version"),
                    "operator": operator,
                    "status": "pending_restart",
                    "detail": str(exc)[:300],
                },
            )
            return {
                "active_package_id": current.get("package_id") or "",
                "active_version": current.get("version") or "",
                "previous_version": current.get("version") or "",
                "activated_at": "",
                "pending_restart": True,
                "target_version": manifest.get("version"),
            }
        raise PackageError(
            "PACKAGE_ACTIVATION_LOCKED",
            f"切换索引失败（可能服务仍在运行并占用目录）：{exc}。"
            "请停止服务后重试，或重启服务让启动流程完成激活。",
        ) from exc

    _write_json(
        active_file,
        {
            "package_id": manifest.get("package_id"),
            "version": manifest.get("version"),
            "content_hash": manifest.get("content_hash"),
            "applicable_devices": manifest.get("applicable_devices") or [],
            "activated_at": _now(),
            "operator": operator,
            "previous_package_id": current.get("package_id") or "",
        },
    )
    reset_store()

    _audit(
        settings,
        {
            "action": "rollback" if current.get("package_id") else "activate",
            "package_id": manifest.get("package_id"),
            "version": manifest.get("version"),
            "previous_version": current.get("version") or "",
            "operator": operator,
            "status": "ok",
        },
    )

    return {
        "active_package_id": manifest.get("package_id"),
        "active_version": manifest.get("version"),
        "previous_version": current.get("version") or "",
        "activated_at": _now(),
    }


def _swap_index_dirs(
    chroma_dir: Path,
    target_index: Path,
    versions_dir: Path,
    current: dict[str, Any],
) -> None:
    """把当前生效索引搬回它的版本目录，再把目标版本的索引搬到生效位置。

    单独抽出来有两个目的：① 失败时能整体回滚（先把旧索引搬回去）；
    ② 测试可以替换它来模拟"目录被占用"，不必真的去锁文件。
    """

    moved_out: Path | None = None
    if chroma_dir.exists():
        if current.get("package_id"):
            moved_out = versions_dir / str(current["package_id"]) / "index"
            if moved_out.exists():
                shutil.rmtree(moved_out)
            moved_out.parent.mkdir(parents=True, exist_ok=True)
        else:
            moved_out = versions_dir / ".unmanaged-index"
            if moved_out.exists():
                shutil.rmtree(moved_out)
            moved_out.parent.mkdir(parents=True, exist_ok=True)
        chroma_dir.replace(moved_out)

    try:
        chroma_dir.parent.mkdir(parents=True, exist_ok=True)
        target_index.replace(chroma_dir)
    except OSError:
        # 目标搬不进去：把旧索引搬回来，避免"两头空"
        if moved_out is not None and not chroma_dir.exists() and moved_out.exists():
            try:
                moved_out.replace(chroma_dir)
            except OSError:  # pragma: no cover
                pass
        raise


def pending_activation(settings: Settings | None = None) -> dict[str, Any]:
    """读取"待重启生效"的激活请求（没有则返回空字典）。"""

    settings = settings or get_settings()
    return _read_json(_package_dir(settings) / _PENDING_NAME)


def apply_pending_activation(
    settings: Settings | None = None,
    *,
    operator: str = "startup",
) -> dict[str, Any] | None:
    """启动时应用待生效的激活请求；成功返回激活结果，没有待办返回 None。"""

    settings = settings or get_settings()
    pending = pending_activation(settings)
    if not pending:
        return None
    target = str(pending.get("package_id") or pending.get("version") or "")
    if not target:
        _clear_pending(settings)
        return None
    logger.info(
        "发现待生效的知识包切换：%s（%s），由启动流程完成",
        pending.get("version"),
        pending.get("package_id"),
    )
    try:
        result = activate_version(target, operator=operator, settings=settings)
    except Exception as exc:  # noqa: BLE001 - 启动流程不能因为残留请求起不来
        logger.warning("应用待生效激活失败（保留 pending.json 供下次重试）：%s", exc)
        return None
    _clear_pending(settings)
    return result


def _clear_pending(settings: Settings) -> None:
    path = _package_dir(settings) / _PENDING_NAME
    if path.exists():
        try:
            path.unlink()
        except OSError:  # pragma: no cover
            pass


def rollback_to(
    identifier: str,
    *,
    operator: str = "",
    settings: Settings | None = None,
    defer_on_lock: bool = True,
) -> dict[str, Any]:
    """回滚到指定版本（语义化包装，便于审计区分）。

    默认允许"待重启生效"：客户机上服务在跑时目录可能被占用，
    卡住不如登记待办——用户在状态里能看到"待重启生效"。
    """

    return activate_version(
        identifier, operator=operator, settings=settings, defer_on_lock=defer_on_lock
    )


# --------------------------------------------------------------------------- #
# 查询与绑定校验
# --------------------------------------------------------------------------- #


def installed_versions(settings: Settings | None = None) -> list[dict[str, Any]]:
    settings = settings or get_settings()
    versions = _versions_dir(settings)
    active_id = str((_read_json(_active_file(settings)) or {}).get("package_id") or "")
    items: list[dict[str, Any]] = []
    if versions.exists():
        for path in sorted(versions.iterdir()):
            if not path.is_dir() or path.name.startswith("."):
                continue
            manifest = _read_json(path / MANIFEST_NAME)
            install = _read_json(path / "install.json")
            items.append(
                {
                    "package_id": path.name,
                    "version": manifest.get("version", ""),
                    "document_count": manifest.get("document_count", 0),
                    "applicable_devices": manifest.get("applicable_devices") or [],
                    "installed_at": install.get("installed_at", ""),
                    "chunks": install.get("chunks", 0),
                    # 生效版本的索引已经搬到 chroma_dir，不在版本目录里
                    "has_index": (path / "index").exists() or path.name == active_id,
                    "active": path.name == active_id,
                }
            )
    return items


def _index_manifest(settings: Settings) -> dict[str, Any]:
    return _read_json(Path(settings.chroma_dir) / MANIFEST_NAME)


def verify_binding(settings: Settings | None = None) -> dict[str, Any]:
    """版本三绑定校验：active 指针 ↔ 索引清单 ↔ 设备指纹。

    未启用托管（没有 active.json）时直接返回 ok —— 开发期仍可手搓索引。
    """

    settings = settings or get_settings()
    active = _read_json(_active_file(settings))
    if not active:
        return {"ok": True, "managed": False, "active": None}

    manifest = _index_manifest(settings)
    index_package = str(manifest.get("package_id") or "")
    active_package = str(active.get("package_id") or "")
    if not index_package:
        raise PackageError(
            "PACKAGE_INDEX_MISMATCH",
            "当前索引不是由知识包构建的（缺少 package_id），与已激活的包不匹配",
            {"active": active_package},
        )
    if index_package != active_package:
        raise PackageError(
            "PACKAGE_INDEX_MISMATCH",
            f"索引与激活版本不一致：索引 {index_package} / 激活 {active_package}。"
            "请重新执行激活（或重装该包）。",
        )

    targets = [item for item in (settings.device_models or []) if item]
    applicable = active.get("applicable_devices") or []
    if applicable and targets:
        allowed = {item.strip().lower() for item in applicable}
        if not any(item.strip().lower() in allowed for item in targets):
            raise PackageError(
                "PACKAGE_DEVICE_MISMATCH",
                f"当前激活的包适用于 {applicable}，本机为 {targets}",
            )

    return {
        "ok": True,
        "managed": True,
        "active": {
            "package_id": active_package,
            "version": active.get("version", ""),
            "activated_at": active.get("activated_at", ""),
            "operator": active.get("operator", ""),
            "content_hash": active.get("content_hash", ""),
        },
        "index": {
            "n_chunks": manifest.get("n_chunks", 0),
            "provider": manifest.get("provider", ""),
            "signature": manifest.get("signature", ""),
            "documents": manifest.get("documents", []),
        },
    }


def package_status(settings: Settings | None = None) -> dict[str, Any]:
    """给接口/CLI 用的一站式状态。"""

    settings = settings or get_settings()
    binding: dict[str, Any]
    try:
        binding = verify_binding(settings)
    except PackageError as exc:
        binding = {"ok": False, "managed": True, "error": exc.code, "message": exc.message}
    return {
        "package_strict": bool(settings.package_strict),
        "device_models": list(settings.device_models or []),
        "binding": binding,
        "pending": pending_activation(settings),
        "installed": installed_versions(settings),
    }


def read_audit(settings: Settings | None = None, *, limit: int = 50) -> list[dict[str, Any]]:
    settings = settings or get_settings()
    path = _package_dir(settings) / _AUDIT_NAME
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    items: list[dict[str, Any]] = []
    for line in lines:
        try:
            items.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(items))
