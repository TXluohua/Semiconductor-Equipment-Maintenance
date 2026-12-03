"""设备面板路由：台账、长期记忆、故障申报、返厂维修、转人工。

权限
----
- 整个面板**只对客户子系统开放**（主公司 `SYSTEM_ROLE=oem` 调用直接 403）；
- 建设备、申报、返厂：管理员；
- 查询设备/记忆、转人工：所有登录用户。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..security.auth import AuthUser
from ..services import device_service
from . import ApiError, get_trace_id, require_admin, require_customer, require_user

router = APIRouter(tags=["设备面板"])


class DeviceCreateBody(BaseModel):
    device_no: str = Field(min_length=1, max_length=64)
    model: str = ""
    site: str = ""


class NoteBody(BaseModel):
    note: str = Field(default="", max_length=1000)


class HandoffBody(BaseModel):
    device_no: str = ""
    session_id: str = ""
    question: str = Field(default="", max_length=2000)


def _raise_service_error(exc: Exception) -> None:
    from ..schemas import ServiceError

    if isinstance(exc, ServiceError):
        raise ApiError(exc.status_code, exc.code, exc.message, exc.detail or None) from exc
    raise exc


@router.get("/devices", summary="设备列表（客户子系统）")
async def list_devices(user: AuthUser = Depends(require_customer)) -> dict[str, Any]:
    try:
        items = await device_service.list_devices()
    except Exception as exc:  # noqa: BLE001
        _raise_service_error(exc)
    return {"items": items}


@router.post("/devices", status_code=201, summary="新建设备编号")
async def create_device(
    payload: DeviceCreateBody,
    user: AuthUser = Depends(require_customer),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    try:
        return await device_service.create_device(
            payload.device_no, model=payload.model, site=payload.site
        )
    except Exception as exc:  # noqa: BLE001
        _raise_service_error(exc)


@router.get("/devices/{device_no}/summary", summary="设备状态与故障记忆")
async def device_summary(
    device_no: str,
    user: AuthUser = Depends(require_customer),
) -> dict[str, Any]:
    try:
        return await device_service.summary(device_no)
    except Exception as exc:  # noqa: BLE001
        _raise_service_error(exc)


@router.post("/devices/{device_no}/report", summary="故障申报（管理员）")
async def report_device_fault(
    device_no: str,
    payload: NoteBody,
    user: AuthUser = Depends(require_customer),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    note = payload.note.strip()
    if not note:
        raise ApiError(400, "NOTE_REQUIRED", "请填写故障现象")
    try:
        return await device_service.report_fault(device_no, note=note, operator=user.username)
    except Exception as exc:  # noqa: BLE001
        _raise_service_error(exc)


@router.post("/devices/{device_no}/return", summary="返厂维修（管理员）")
async def return_device(
    device_no: str,
    payload: NoteBody,
    user: AuthUser = Depends(require_customer),
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    try:
        return await device_service.request_return(
            device_no, note=payload.note.strip(), operator=user.username
        )
    except Exception as exc:  # noqa: BLE001
        _raise_service_error(exc)


@router.post("/devices/{device_no}/handoff", summary="转人工")
async def handoff(
    device_no: str,
    payload: HandoffBody,
    user: AuthUser = Depends(require_customer),
) -> dict[str, Any]:
    try:
        return await device_service.create_handoff(
            device_no=payload.device_no or device_no,
            session_id=payload.session_id,
            question=payload.question,
            created_by=user.username,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_service_error(exc)
