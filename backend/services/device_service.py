"""设备台账、故障长期记忆、返厂维修与转人工。

设计要点
--------
- **设备编号是主键**：故障、申报、返厂全部挂在 `device_no` 上，工程师提问先选设备；
- **长期记忆不喂给生成模型**（避免污染引用），而是作为「侧栏提示 + 申报数据」：
  每次问答自动落一条 `device_fault`，侧栏用相似度给出「疑似复发」提示；
- **权限**：设备面板只对客户子系统开放；申报/返厂只对子系统管理员开放；转人工所有登录用户可用。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import jieba
from sqlalchemy import func, select

from .. import db
from ..schemas import ServiceError

#: 复发判定阈值（问句关键词 Jaccard）
RECURRENCE_THRESHOLD = 0.45
#: 侧栏展示的最近故障条数
SUMMARY_LIMIT = 8


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _require_db() -> None:
    if not db.is_available():
        raise ServiceError(503, "DATABASE_UNAVAILABLE", "数据库不可用，设备记录暂时无法读写")


def _tokens(text: str) -> set[str]:
    """中文分词 + 过滤：只保留长度 >= 2 的词，去掉问号/虚词。"""

    cleaned = re.sub(r"[\s，。！？、,.!?：:；;（）()【】\[\]]+", " ", text or "")
    return {word for word in jieba.cut(cleaned) if len(word.strip()) >= 2}


def _similarity(a: str, b: str) -> float:
    left, right = _tokens(a), _tokens(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _iso(value: datetime | None) -> str:
    return value.isoformat() if value else ""


async def list_devices() -> list[dict[str, Any]]:
    _require_db()
    async with db.session_scope() as session:
        counts = (
            select(db.DeviceFault.device_no, func.count(db.DeviceFault.id).label("cnt"))
            .group_by(db.DeviceFault.device_no)
            .subquery()
        )
        last = (
            select(db.Device.device_no, func.max(db.DeviceFault.occurred_at).label("last_at"))
            .join(db.DeviceFault, db.DeviceFault.device_no == db.Device.device_no, isouter=True)
            .group_by(db.Device.device_no)
            .subquery()
        )
        rows = (
            await session.execute(
                select(db.Device, func.coalesce(counts.c.cnt, 0), last.c.last_at)
                .outerjoin(counts, counts.c.device_no == db.Device.device_no)
                .outerjoin(last, last.c.device_no == db.Device.device_no)
                .order_by(db.Device.device_no.asc())
            )
        ).all()
        return [
            {
                "device_no": device.device_no,
                "model": device.model,
                "site": device.site,
                "status": device.status,
                "fault_count": int(cnt or 0),
                "last_fault_at": _iso(last_at),
            }
            for device, cnt, last_at in rows
        ]


async def create_device(device_no: str, *, model: str = "", site: str = "") -> dict[str, Any]:
    device_no = (device_no or "").strip().upper()
    if not device_no:
        raise ServiceError(400, "DEVICE_NO_REQUIRED", "设备编号不能为空")
    _require_db()
    async with db.session_scope() as session:
        exists = (
            await session.execute(select(db.Device).where(db.Device.device_no == device_no))
        ).scalars().first()
        if exists is not None:
            raise ServiceError(409, "DEVICE_EXISTS", f"设备编号已存在：{device_no}")
        row = db.Device(device_no=device_no, model=model.strip(), site=site.strip())
        session.add(row)
        await session.flush()
        return {
            "device_no": row.device_no,
            "model": row.model,
            "site": row.site,
            "status": row.status,
        }


async def get_device(device_no: str) -> dict[str, Any]:
    _require_db()
    async with db.session_scope() as session:
        row = (
            await session.execute(
                select(db.Device).where(db.Device.device_no == (device_no or "").strip().upper())
            )
        ).scalars().first()
        if row is None:
            raise ServiceError(404, "DEVICE_NOT_FOUND", f"设备不存在：{device_no}")
        return {
            "device_no": row.device_no,
            "model": row.model,
            "site": row.site,
            "status": row.status,
        }


def _fault_view(row: db.DeviceFault) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "question": row.question,
        "answer": row.answer,
        "status_label": row.status_label,
        "confidence": round(float(row.confidence or 0), 3),
        "note": row.note,
        "recorded_by": row.recorded_by,
        "occurred_at": _iso(row.occurred_at),
    }


async def summary(device_no: str, *, limit: int = SUMMARY_LIMIT) -> dict[str, Any]:
    """侧栏数据：设备信息 + 最近故障 + 复发判断 + 返厂可用数据。"""

    device = await get_device(device_no)
    device_no = device["device_no"]
    _require_db()
    async with db.session_scope() as session:
        rows = (
            (
                await session.execute(
                    select(db.DeviceFault)
                    .where(db.DeviceFault.device_no == device_no)
                    .order_by(db.DeviceFault.id.desc())
                    .limit(max(1, min(limit, 50)))
                )
            )
            .scalars()
            .all()
        )
        faults = [_fault_view(row) for row in rows]

    recurrence: dict[str, Any] | None = None
    if len(faults) >= 2:
        latest = faults[0]
        # 优先和「同类上一条」比（问答对问答、申报对申报）；没有同类再退到最近一条
        previous = next(
            (item for item in faults[1:] if item["kind"] == latest["kind"]), None
        ) or next((item for item in faults[1:] if item["kind"] in ("qa", "report")), None)
        score = (
            _similarity(latest.get("question", ""), previous.get("question", ""))
            if previous
            else 0.0
        )
        if previous and score >= RECURRENCE_THRESHOLD:
            recurrence = {
                "score": round(score, 2),
                "previous_at": previous["occurred_at"],
                "previous_question": previous["question"],
                "previous_id": previous["id"],
            }

    return {
        "device": device,
        "faults": faults,
        "recurrence": recurrence,
        "counts": {
            "faults": len(faults),
            "reports": sum(1 for item in faults if item["kind"] == "report"),
            "returns": sum(1 for item in faults if item["kind"] == "return"),
        },
    }


async def record_fault(
    device_no: str,
    *,
    kind: str = "qa",
    question: str = "",
    answer: str = "",
    status_label: str = "",
    confidence: float = 0.0,
    recorded_by: str = "",
    note: str = "",
) -> int | None:
    """落一条故障记录；失败不抛（不能因为记忆写失败影响回答）。"""

    if not device_no or not db.is_available():
        return None
    try:
        async with db.session_scope() as session:
            exists = (
                await session.execute(
                    select(db.Device.device_no).where(
                        db.Device.device_no == device_no.strip().upper()
                    )
                )
            ).scalars().first()
            if not exists:
                return None
            row = db.DeviceFault(
                device_no=device_no.strip().upper(),
                kind=kind,
                question=question,
                answer=answer,
                status_label=status_label,
                confidence=float(confidence or 0),
                recorded_by=recorded_by,
                note=note,
            )
            session.add(row)
            await session.flush()
            return row.id
    except Exception:  # noqa: BLE001 - 记忆写失败不影响主链路
        return None


async def report_fault(device_no: str, *, note: str, operator: str) -> dict[str, Any]:
    """故障申报：写一条 report 记录，返回可上报的数据摘要。"""

    device = await get_device(device_no)
    fault_id = await record_fault(
        device["device_no"], kind="report", question=note, note=note, recorded_by=operator, status_label="reported"
    )
    data = await summary(device["device_no"])
    return {
        "device": device,
        "fault_id": fault_id,
        "report": {
            "device_no": device["device_no"],
            "operator": operator,
            "note": note,
            "recent_faults": data["faults"][:5],
            "generated_at": _iso(_now()),
        },
    }


async def request_return(device_no: str, *, note: str, operator: str) -> dict[str, Any]:
    """返厂维修：设备状态置 repair，并写一条 return 记录。"""

    device = await get_device(device_no)
    _require_db()
    async with db.session_scope() as session:
        row = (
            await session.execute(select(db.Device).where(db.Device.device_no == device["device_no"]))
        ).scalars().first()
        if row is not None:
            row.status = "repair"
    fault_id = await record_fault(
        device["device_no"], kind="return", question=note, note=note, recorded_by=operator, status_label="returning"
    )
    data = await summary(device["device_no"])
    return {
        "device": data["device"],
        "fault_id": fault_id,
        "return": {
            "device_no": device["device_no"],
            "operator": operator,
            "note": note,
            "faults": data["faults"][:10],
            "generated_at": _iso(_now()),
        },
    }


async def create_handoff(
    *, device_no: str = "", session_id: str = "", question: str = "", created_by: str = ""
) -> dict[str, Any]:
    """转人工：生成工单号，等本家公司人工接手。"""

    _require_db()
    ticket_no = f"HO-{_now().strftime('%Y%m%d')}-{int(_now().timestamp() * 1000) % 100000:05d}"
    async with db.session_scope() as session:
        row = db.Handoff(
            ticket_no=ticket_no,
            device_no=(device_no or "").strip().upper(),
            session_id=session_id,
            question=question,
            created_by=created_by,
        )
        session.add(row)
        await session.flush()
        return {
            "ticket_no": ticket_no,
            "status": row.status,
            "created_at": _iso(row.created_at),
        }
