"""管理路由（开发文档 6.2：文档入库 / 索引重建 / 切片查询）。

本模块只做 HTTP 翻译：取参 -> 调 service -> 返回。
接口契约见 接口文档.md §4.7 - §4.10。

service 契约（backend/services/kb_service.py 需实现，全部 async）：

    create_document(file, *, doc_title, version, category, uploader, trace_id)
        -> DocumentRef(doc_id, job_id, status)          # 立即返回 202，入库异步执行

    rebuild_index(*, scope, force, trace_id) -> str     # job_id

    get_job(job_id) -> JobStatusResponse | None         # None 表示任务不存在

    list_chunks(*, doc_id, q, page, limit, offset, trace_id)
        -> tuple[list[ChunkItem], int]
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, Query, UploadFile, status

from pydantic import BaseModel

from ..schemas import (
    ChunkListResponse,
    DocumentListResponse,
    DocumentUploadResponse,
    FrequentQuestionListResponse,
    IndexRebuildRequest,
    JobStatusResponse,
)
from . import ApiError, get_chat_service, get_kb_service, get_trace_id, require_admin
from ..security.auth import AuthUser
from ..security.users import create_user as create_user_account
from ..security.users import list_users, update_user

router = APIRouter(tags=["管理"])


@router.post(
    "/admin/documents",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="上传文档并触发入库",
)
async def upload_document(
    file: UploadFile = File(..., description="PDF / MD / TXT / DOCX / PPTX / XLSX"),
    doc_title: str = Form(..., description="文档标题"),
    version: str = Form(..., description="文档版本号，元数据完整性要求必填"),
    category: str = Form(..., description="设备维护 / 工艺 / 标准"),
    uploader: str | None = Form(default=None),
    user: AuthUser = Depends(require_admin),
    service: Any = Depends(get_kb_service),
    trace_id: str = Depends(get_trace_id),
) -> DocumentUploadResponse:
    """上传文档并触发入库流水线（FR-08）：解析 -> 抽图 -> 清洗 -> 切片 -> 向量化 -> 入库。

    **长耗时任务，异步执行**：立即返回 job_id，用 GET /api/admin/jobs/{job_id} 查进度。
    version 必填，因为切片元数据完整率 100% 要求 page + version 齐备。
    """

    result = await service.create_document(
        file,
        doc_title=doc_title,
        version=version,
        category=category,
        uploader=uploader,
        trace_id=trace_id,
    )
    return DocumentUploadResponse(
        doc_id=result.doc_id,
        job_id=result.job_id,
        status=result.status,
        trace_id=trace_id,
    )


@router.post(
    "/admin/index/rebuild",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
    summary="一键重建索引",
)
async def rebuild_index(
    payload: IndexRebuildRequest | None = None,
    user: AuthUser = Depends(require_admin),
    service: Any = Depends(get_kb_service),
    trace_id: str = Depends(get_trace_id),
) -> dict[str, Any]:
    """一键重建索引（FR-08，验收标准 <= 5 分钟）。

    注：开发文档 §5.4 的接口表遗漏了本接口，但与 §6.2 规定的 admin.py 职责一致，
    已在 接口文档.md §4.8 补充。请求体可省略，等价于 scope=all, force=false。
    """

    options = payload or IndexRebuildRequest()
    job_id = await service.rebuild_index(scope=options.scope, force=options.force, trace_id=trace_id)
    return {"job_id": job_id, "status": "running", "trace_id": trace_id}


@router.get("/admin/jobs/{job_id}", response_model=JobStatusResponse, summary="任务进度")
async def get_job(
    job_id: str,
    service: Any = Depends(get_kb_service),
    trace_id: str = Depends(get_trace_id),
) -> JobStatusResponse:
    """查询异步任务（文档入库 / 索引重建）进度。"""

    job = await service.get_job(job_id)
    if job is None:
        raise ApiError(404, "JOB_NOT_FOUND", f"任务不存在：{job_id}")
    return JobStatusResponse.model_validate(job)


@router.get("/admin/chunks", response_model=ChunkListResponse, summary="切片查询")
async def list_chunks(
    doc_id: int | None = Query(default=None, description="按文档过滤"),
    q: str | None = Query(default=None, description="按内容模糊搜索"),
    page: int | None = Query(default=None, description="按页码过滤"),
    limit: int = Query(default=20, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    service: Any = Depends(get_kb_service),
    trace_id: str = Depends(get_trace_id),
) -> ChunkListResponse:
    """切片查询，**调分块参数时用**（开发文档 §6.2）。"""

    items, total = await service.list_chunks(
        doc_id=doc_id, q=q, page=page, limit=limit, offset=offset, trace_id=trace_id
    )
    return ChunkListResponse(items=items, total=total, limit=limit, offset=offset, trace_id=trace_id)


@router.get(
    "/admin/questions/top",
    response_model=FrequentQuestionListResponse,
    summary="高频问题榜",
)
async def top_questions(
    limit: int = Query(default=20, ge=1, le=200, description="返回条数"),
    min_count: int = Query(default=1, ge=1, description="被问次数下限"),
    service: Any = Depends(get_chat_service),
    trace_id: str = Depends(get_trace_id),
) -> FrequentQuestionListResponse:
    """高频问题统计（FR-09 本期交付）。

    同一问题的不同标点/空格写法会归并计数。
    用途：反推培训内容与知识补充方向（开发文档 FR-09「高频问题记录」）。
    """

    items = await service.top_questions(limit=limit, min_count=min_count)
    return FrequentQuestionListResponse(
        items=items, total=len(items), limit=limit, trace_id=trace_id
    )

@router.get(
    "/admin/documents",
    response_model=DocumentListResponse,
    summary="文档列表",
)
async def list_documents(
    q: str | None = Query(default=None, description="标题/分类/版本模糊搜索"),
    status_filter: str | None = Query(default=None, alias="status", description="processing / ready / failed"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    service: Any = Depends(get_kb_service),
    trace_id: str = Depends(get_trace_id),
) -> DocumentListResponse:
    """已入库文档列表（按上传时间倒序）。**只读**，任何角色都能看。"""

    items, total = await service.list_documents(
        q=q, status=status_filter, limit=limit, offset=offset, trace_id=trace_id
    )
    return DocumentListResponse(
        items=items, total=total, limit=limit, offset=offset, trace_id=trace_id
    )


@router.delete(
    "/admin/documents/{doc_id}",
    summary="删除文档（仅 admin）",
)
async def delete_document(
    doc_id: int,
    purge_chunks: bool = Query(default=True, description="是否同时删除向量切片"),
    user: AuthUser = Depends(require_admin),
    service: Any = Depends(get_kb_service),
    trace_id: str = Depends(get_trace_id),
) -> dict[str, Any]:
    """删除一份文档：切片、抽图、上传文件、数据库行一起清掉。

    破坏性且不可撤销，因此**只允许 admin**（FR-11）。
    工程师身份调用会得到 403 PERMISSION_DENIED。
    """

    return await service.delete_document(
        doc_id, user_role=user.role, purge_chunks=purge_chunks, trace_id=trace_id
    )


# --------------------------------------------------------------------------- #
# 账号管理（子系统管理员在本地建号；主公司不远程建号）
# --------------------------------------------------------------------------- #


class UserCreateBody(BaseModel):
    username: str
    password: str
    role: str = "engineer"


class UserPatchBody(BaseModel):
    role: str | None = None
    enabled: bool | None = None


@router.get("/admin/users", summary="账号列表")
async def admin_list_users(user: AuthUser = Depends(require_admin)) -> dict[str, Any]:
    return {"items": await list_users()}


@router.post("/admin/users", status_code=status.HTTP_201_CREATED, summary="创建账号")
async def admin_create_user(
    payload: UserCreateBody,
    user: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    try:
        return await create_user_account(payload.username, payload.password, role=payload.role)
    except (ValueError, RuntimeError) as exc:
        raise ApiError(400, "USER_INVALID", str(exc)) from exc


@router.patch("/admin/users/{user_id}", summary="改角色 / 停用账号")
async def admin_patch_user(
    user_id: int,
    payload: UserPatchBody,
    user: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    if user_id == user.user_id and payload.enabled is False:
        raise ApiError(400, "USER_SELF_DISABLE", "不能停用当前登录账号")
    try:
        return await update_user(user_id, role=payload.role, enabled=payload.enabled)
    except ValueError as exc:
        raise ApiError(404, "USER_NOT_FOUND", str(exc)) from exc
