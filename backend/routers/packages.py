"""知识包交付路由（GET 状态 / 导入 / 回滚 / 审计）。

与 admin 路由分开的原因：`admin` 管的是「知识库内容」（上传文档、重建索引），
这里管的是「交付物」（一个签名的包）。两者权限与操作节奏都不同：
内容入库是编辑动作，包导入是运维动作（通常由客户 IT 执行）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from pydantic import BaseModel, Field

from . import ApiError, get_package_service, get_trace_id, require_admin, require_user
from ..security.auth import AuthUser

router = APIRouter(tags=["知识包"])


class RollbackRequest(BaseModel):
    """回滚/灰度切换请求。"""

    version: str = Field(
        min_length=1,
        description="目标版本：包 ID（pkg-xxxx）或版本号（如 2026.11.1）",
    )
    operator: str = Field(default="", description="操作人（审计用）")
    scope_devices: list[str] = Field(
        default_factory=list,
        description="灰度批次：只在这些设备型号上激活；留空表示全部机型",
    )
    scope_percentage: int | None = Field(
        default=None,
        ge=0,
        le=100,
        description="按比例灰度：0-100，按设备标识稳定哈希取桶；留空=全部",
    )


class UninstallRequest(BaseModel):
    """卸载非生效版本。"""

    version: str = Field(min_length=1, description="包 ID 或版本号（不能是当前生效版本）")
    operator: str = Field(default="", description="操作人（审计用）")


class AckRequest(BaseModel):
    """确认安全通告。"""

    operator: str = Field(default="", description="操作人（审计用）")
    note: str = Field(default="", max_length=500, description="确认备注")


@router.get("/admin/package", summary="当前知识包状态")
async def package_status_endpoint(
    user: AuthUser = Depends(require_user),
    service: Any = Depends(get_package_service),
    trace_id: str = Depends(get_trace_id),
) -> dict[str, Any]:
    """返回：是否托管、当前激活版本、三绑定是否成立、已安装版本列表、最近审计。"""

    return await service.status(trace_id=trace_id)


@router.post(
    "/admin/package/import",
    status_code=status.HTTP_202_ACCEPTED,
    summary="导入知识包（异步）",
)
async def import_package_endpoint(
    file: UploadFile = File(..., description="知识包 zip（含 manifest.json 与 signature.sig）"),
    activate: bool = Form(default=True, description="导入后是否立即生效"),
    replace: bool = Form(default=False, description="同包已存在时是否覆盖"),
    operator: str = Form(default="", description="操作人（审计用）"),
    user: AuthUser = Depends(require_admin),
    scope_devices: str = Form(
        default="",
        description="灰度批次：只在这些设备型号上激活，逗号分隔；留空=全部",
    ),
    scope_percentage: int | None = Form(
        default=None,
        description="按比例灰度 0-100（按设备标识稳定哈希）；留空=全部",
    ),
    service: Any = Depends(get_package_service),
    trace_id: str = Depends(get_trace_id),
) -> dict[str, str]:
    """校验签名与哈希后异步入库；立即返回 job_id，用 GET /api/admin/package/jobs/{id} 查进度。"""

    if not str(getattr(file, "filename", "")).lower().endswith(".zip"):
        raise ApiError(415, "UNSUPPORTED_PACKAGE_TYPE", "知识包必须是 .zip 文件")
    scope = [item.strip() for item in scope_devices.split(",") if item.strip()]
    job_id = await service.start_install(
        file,
        activate=activate,
        replace=replace,
        operator=operator or user.username,
        scope_devices=scope,
        scope_percentage=scope_percentage,
        trace_id=trace_id,
    )
    return {"job_id": job_id, "status": "pending"}


@router.get("/admin/package/jobs/{job_id}", summary="导入任务进度")
async def package_job_endpoint(
    job_id: str,
    service: Any = Depends(get_package_service),
) -> dict[str, Any]:
    job = await service.get_job(job_id)
    if job is None:
        raise ApiError(404, "JOB_NOT_FOUND", f"任务不存在：{job_id}")
    return job


@router.post("/admin/package/rollback", summary="回滚到指定版本")
async def rollback_endpoint(
    payload: RollbackRequest,
    user: AuthUser = Depends(require_admin),
    service: Any = Depends(get_package_service),
    trace_id: str = Depends(get_trace_id),
) -> dict[str, Any]:
    """切回历史版本；底层是索引目录切换，秒级完成（服务运行时可能需重启）。"""

    return await service.rollback(
        payload.version,
        operator=payload.operator or user.username,
        scope_devices=payload.scope_devices,
        scope_percentage=payload.scope_percentage,
        trace_id=trace_id,
    )


@router.post("/admin/package/uninstall", summary="卸载非生效版本")
async def uninstall_endpoint(
    payload: UninstallRequest,
    user: AuthUser = Depends(require_admin),
    service: Any = Depends(get_package_service),
    trace_id: str = Depends(get_trace_id),
) -> dict[str, Any]:
    """删除某个历史版本的文档与索引（不能是当前生效版本）。"""

    return await service.uninstall(
        payload.version, operator=payload.operator or user.username, trace_id=trace_id
    )


@router.get("/admin/package/receipts", summary="通告回执队列")
async def receipts_endpoint(
    limit: int = Query(default=20, ge=1, le=100),
    user: AuthUser = Depends(require_user),
    service: Any = Depends(get_package_service),
    trace_id: str = Depends(get_trace_id),
) -> dict[str, Any]:
    """回执投递通道、待发队列与最近记录。"""

    return await service.receipts(limit=limit, trace_id=trace_id)


@router.post("/admin/package/receipts/flush", summary="重试投递回执")
async def flush_receipts_endpoint(
    user: AuthUser = Depends(require_admin),
    service: Any = Depends(get_package_service),
    trace_id: str = Depends(get_trace_id),
) -> dict[str, Any]:
    """把 outbox 里待发的回执重试一遍（配置了 receipt_url 才有意义）。"""

    return await service.flush_receipt_outbox(trace_id=trace_id)


@router.post("/admin/package/ack", summary="确认安全通告（已知悉）")
async def ack_endpoint(
    payload: AckRequest,
    user: AuthUser = Depends(require_admin),
    service: Any = Depends(get_package_service),
    trace_id: str = Depends(get_trace_id),
) -> dict[str, Any]:
    """安全类更新导入后，管理员点「已知悉」：写回 active.json 并留审计。"""

    return await service.acknowledge(
        operator=payload.operator or user.username, note=payload.note, trace_id=trace_id
    )


@router.get("/admin/package/history", summary="安装与回滚审计")
async def history_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    service: Any = Depends(get_package_service),
    trace_id: str = Depends(get_trace_id),
) -> list[dict[str, Any]]:
    return await service.history(limit=limit, trace_id=trace_id)
