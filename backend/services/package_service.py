"""知识包交付服务：导入 / 回滚 / 状态 / 审计（供路由与 CLI 共用）。

为什么要异步 job
----------------
导入一个包含几百份文档的包，需要在客户机上重建索引，耗时以分钟计。
同步 HTTP 请求会被浏览器/网关超时截断，客户端拿不到结果、服务端还在跑，
最后既不知道成没成功，也无法重试。所以导入做成 job：
    提交 -> 立刻返回 job_id -> 轮询进度 -> 成功后查状态
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from .. import db
from ..packaging import (
    PackageError,
    ack_notice,
    flush_receipts,
    outbox_status,
    uninstall_version,
    install_package,
    package_status,
    read_audit,
    rollback_to,
)
from ..schemas import ServiceError

logger = logging.getLogger(__name__)

#: 进程内 job 表（与 kb_service 的做法一致：导入任务不跨进程持久化）
_JOBS: dict[str, "InstallJob"] = {}
#: 保留的最近任务数，避免长跑进程无限增长
_MAX_JOBS = 50


@dataclass
class InstallJob:
    job_id: str
    status: str = "pending"  # pending / running / succeeded / failed
    progress: float = 0.0
    message: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "progress": round(self.progress, 3),
            "message": self.message,
            "result": self.result,
            "error": self.error,
            "elapsed_s": round((self.finished_at or time.time()) - self.started_at, 2),
        }


def _prune() -> None:
    if len(_JOBS) <= _MAX_JOBS:
        return
    finished = sorted(
        (job for job in _JOBS.values() if job.status in {"succeeded", "failed"}),
        key=lambda item: item.started_at,
    )
    for job in finished[: max(0, len(_JOBS) - _MAX_JOBS)]:
        _JOBS.pop(job.job_id, None)


async def _write_db_audit(record: dict[str, Any]) -> None:
    """数据库审计（失败只告警：JSONL 已经写过一份）。"""

    if not db.is_available():
        return
    try:
        async with db.session_scope() as session:
            session.add(
                db.PackageInstall(
                    package_id=str(record.get("package_id") or ""),
                    version=str(record.get("version") or ""),
                    action=str(record.get("action") or ""),
                    operator=str(record.get("operator") or ""),
                    status=str(record.get("status") or ""),
                    previous_version=str(record.get("previous_version") or ""),
                    detail=str(record.get("detail") or "")[:4000],
                )
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("写入知识包审计失败（JSONL 已记录）：%s", exc)


async def status(trace_id: str = "") -> dict[str, Any]:
    """当前包状态：绑定是否成立 + 已安装版本列表。"""

    data = package_status()
    data["audit"] = read_audit(limit=10)
    return data


async def install(
    file: Any,
    *,
    activate: bool = False,
    replace: bool = False,
    operator: str = "",
    scope_devices: list[str] | None = None,
    trace_id: str = "",
) -> dict[str, Any]:
    """同步安装（CLI 与测试用）；接口层走 start_install 的 job。"""

    raw = await file.read() if hasattr(file, "read") else file
    if isinstance(raw, str):
        raw = raw.encode()
    try:
        result = await install_package(
            raw,
            activate=activate,
            replace=replace,
            operator=operator,
            scope_devices=scope_devices,
            scope_percentage=scope_percentage,
        )
    except PackageError as exc:
        raise ServiceError(
            400 if exc.code != "PACKAGE_VERSION_EXISTS" else 409,
            exc.code,
            exc.message,
            exc.detail or None,
        ) from exc
    await _write_db_audit(
        {
            "action": "install",
            "package_id": result.get("package_id"),
            "version": result.get("version"),
            "operator": operator,
            "status": "ok",
            "detail": f"chunks={result.get('chunks')}",
        }
    )
    return result


async def rollback(
    version: str,
    *,
    operator: str = "",
    scope_devices: list[str] | None = None,
    scope_percentage: int | None = None,
    trace_id: str = "",
) -> dict[str, Any]:
    """回滚/灰度切换到指定版本（包 ID 或版本号）。"""

    try:
        result = rollback_to(
            version,
            operator=operator,
            scope_devices=scope_devices,
            scope_percentage=scope_percentage,
        )
    except PackageError as exc:
        raise ServiceError(
            404 if exc.code == "PACKAGE_NOT_FOUND" else 400,
            exc.code,
            exc.message,
            exc.detail or None,
        ) from exc
    await _write_db_audit(
        {
            "action": "rollback",
            "package_id": result.get("active_package_id"),
            "version": result.get("active_version"),
            "previous_version": result.get("previous_version"),
            "operator": operator,
            "status": "ok",
            "detail": f"scope={scope_devices or 'all'} pct={scope_percentage}",
        }
    )
    return result


async def acknowledge(
    *, operator: str = "", note: str = "", trace_id: str = ""
) -> dict[str, Any]:
    """确认「已知悉」安全通告。"""

    try:
        result = ack_notice(operator=operator, note=note)
    except PackageError as exc:
        raise ServiceError(
            404 if exc.code == "PACKAGE_NOT_FOUND" else 400,
            exc.code,
            exc.message,
            exc.detail or None,
        ) from exc
    await _write_db_audit(
        {
            "action": "notice_ack",
            "package_id": "",
            "version": str(result.get("version") or ""),
            "operator": operator,
            "status": "ok",
            "detail": f"{note} receipt={((result.get('receipt') or {}).get('status'))}",
        }
    )
    return result


async def uninstall(version: str, *, operator: str = "", trace_id: str = "") -> dict[str, Any]:
    """卸载非生效版本。"""

    try:
        result = uninstall_version(version, operator=operator)
    except PackageError as exc:
        status_code = {
            "PACKAGE_NOT_FOUND": 404,
            "PACKAGE_ACTIVE": 409,
            "PACKAGE_PENDING": 409,
        }.get(exc.code, 400)
        raise ServiceError(status_code, exc.code, exc.message, exc.detail or None) from exc
    await _write_db_audit(
        {
            "action": "uninstall",
            "package_id": result.get("package_id"),
            "version": result.get("version"),
            "operator": operator,
            "status": "ok",
        }
    )
    return result


async def receipts(*, limit: int = 20, trace_id: str = "") -> dict[str, Any]:
    data = outbox_status()
    data["items"] = list(data.get("items") or [])[-max(1, min(limit, 100)) :]
    return data


async def flush_receipt_outbox(*, trace_id: str = "") -> dict[str, Any]:
    result = flush_receipts()
    await _write_db_audit(
        {
            "action": "receipt_flush",
            "package_id": "",
            "version": "",
            "operator": "",
            "status": str(result.get("status")),
            "detail": json.dumps(result, ensure_ascii=False),
        }
    )
    return result


async def history(*, limit: int = 50, trace_id: str = "") -> list[dict[str, Any]]:
    """审计历史：数据库优先，数据库不可用时退回 JSONL。"""

    if db.is_available():
        try:
            from sqlalchemy import select

            async with db.session_scope() as session:
                rows = (
                    await session.execute(
                        select(db.PackageInstall)
                        .order_by(db.PackageInstall.id.desc())
                        .limit(max(1, min(limit, 200)))
                    )
                ).scalars().all()
                if rows:
                    return [
                        {
                            "at": row.created_at.isoformat() if row.created_at else "",
                            "action": row.action,
                            "package_id": row.package_id,
                            "version": row.version,
                            "previous_version": row.previous_version,
                            "operator": row.operator,
                            "status": row.status,
                            "detail": row.detail,
                        }
                        for row in rows
                    ]
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询知识包审计失败，退回 JSONL：%s", exc)
    return read_audit(limit=limit)


# --------------------------------------------------------------------------- #
# 异步 job（接口层用）
# --------------------------------------------------------------------------- #


async def _run_install(
    job: InstallJob,
    raw: bytes,
    *,
    activate: bool,
    replace: bool,
    operator: str,
    scope_devices: list[str] | None = None,
    scope_percentage: int | None = None,
) -> None:
    job.status, job.progress, job.message = "running", 0.1, "校验签名与文件哈希…"
    try:
        job.message = "构建索引（这一步最慢）…"
        job.progress = 0.35
        result = await install_package(
            raw,
            activate=activate,
            replace=replace,
            operator=operator,
            scope_devices=scope_devices,
            scope_percentage=scope_percentage,
        )
        job.status, job.progress, job.message = "succeeded", 1.0, "导入完成"
        job.result = result
        await _write_db_audit(
            {
                "action": "install",
                "package_id": result.get("package_id"),
                "version": result.get("version"),
                "operator": operator,
                "status": "ok",
                "detail": f"chunks={result.get('chunks')}",
            }
        )
        logger.info("知识包导入完成：%s（%s 切片）", result.get("version"), result.get("chunks"))
    except PackageError as exc:
        job.status, job.error = "failed", exc.message
        job.message = f"导入失败：{exc.code}"
    except Exception as exc:  # noqa: BLE001
        job.status, job.error = "failed", str(exc)
        job.message = "导入失败（内部错误）"
        logger.exception("知识包导入异常")
    finally:
        job.finished_at = time.time()


async def start_install(
    file: Any,
    *,
    activate: bool = False,
    replace: bool = False,
    operator: str = "",
    scope_devices: list[str] | None = None,
    scope_percentage: int | None = None,
    trace_id: str = "",
) -> str:
    """提交导入任务，返回 job_id。"""

    raw = await file.read() if hasattr(file, "read") else file
    if isinstance(raw, str):
        raw = raw.encode()
    if not raw:
        raise ServiceError(400, "EMPTY_FILE", "上传内容为空")

    job = InstallJob(job_id=uuid.uuid4().hex[:12])
    _JOBS[job.job_id] = job
    _prune()
    asyncio.create_task(  # noqa: RUF006 - 任务句柄由 job 表持有
        _run_install(
            job,
            raw,
            activate=activate,
            replace=replace,
            operator=operator,
            scope_devices=scope_devices,
            scope_percentage=scope_percentage,
        )
    )
    return job.job_id


async def get_job(job_id: str) -> dict[str, Any] | None:
    job = _JOBS.get(job_id)
    return job.as_dict() if job else None
