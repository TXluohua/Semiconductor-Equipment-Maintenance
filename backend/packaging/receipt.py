"""通告回执：把「已知悉」送回原厂，形成闭环。

为什么需要它
------------
M2 的确认只落在客户机（active.json + 审计），原厂并不知道哪家客户确认了、
什么时候确认的。没有回执，安全通告就只是"发出去"，不是"送达并知悉"。

两种投递方式
------------
1. **HTTP**：配置 `RECEIPT_URL`，确认时 POST 一份 JSON 回执；
2. **本地 outbox**：没配地址（或投递失败）时落盘到 `receipt_dir/outbox/`，
   由运维用 `scripts/flush_receipts.py` 或接口重试——Fab 隔离网里这是唯一可行的方式。

纪律
----
- 回执投递**永远不能影响确认本身**：确认先落盘、再尽力投递，失败只记 outbox；
- 回执带 `receipt_id`，原厂可以按它去重；
- 不包含任何文档内容，只有版本与确认元信息。
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..setting import Settings, get_settings

logger = logging.getLogger(__name__)

RECEIPT_TYPE = "notice_ack"
_OUTBOX = "outbox"
_SENT = "sent.jsonl"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dirs(settings: Settings) -> tuple[Path, Path]:
    root = Path(settings.receipt_dir)
    outbox = root / _OUTBOX
    outbox.mkdir(parents=True, exist_ok=True)
    return root, outbox


def build_receipt(
    active: dict[str, Any],
    *,
    operator: str,
    note: str = "",
    settings: Settings | None = None,
) -> dict[str, Any]:
    """由 active.json 生成一份回执（不含文档内容）。"""

    settings = settings or get_settings()
    notice = active.get("notice") or {}
    return {
        "receipt_id": uuid.uuid4().hex,
        "type": RECEIPT_TYPE,
        "sent_at": _now(),
        "package_id": active.get("package_id") or "",
        "version": active.get("version") or "",
        "severity": notice.get("severity") or "security",
        "acknowledged_at": notice.get("acknowledged_at") or "",
        "acknowledged_by": operator or notice.get("acknowledged_by") or "",
        "note": note or notice.get("note") or "",
        "device_id": settings.device_id,
        "device_models": list(settings.device_models or []),
        "app_version": settings.app_version,
    }


def _post(receipt: dict[str, Any], url: str, timeout: float) -> None:
    payload = json.dumps(receipt, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 受控回执地址
        if response.status >= 300:
            raise OSError(f"回执地址返回 {response.status}")


def _save_outbox(receipt: dict[str, Any], settings: Settings, error: str = "") -> Path:
    _, outbox = _dirs(settings)
    record = {**receipt, "queued_at": _now(), "attempts": 0, "last_error": error}
    path = outbox / f"{receipt['receipt_id']}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _append_sent(receipt: dict[str, Any], settings: Settings) -> None:
    root, _ = _dirs(settings)
    with open(root / _SENT, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(receipt, ensure_ascii=False) + "\n")


def deliver(
    receipt: dict[str, Any], *, settings: Settings | None = None
) -> dict[str, Any]:
    """投递一份回执：有地址走 HTTP，否则落本地 outbox。

    返回 {"status": "sent"|"queued", "channel": "http"|"local", "outbox_file": ...}
    """

    settings = settings or get_settings()
    url = (settings.receipt_url or "").strip()
    if not url:
        path = _save_outbox(receipt, settings)
        return {"status": "queued", "channel": "local", "outbox_file": str(path)}
    try:
        _post(receipt, url, float(settings.receipt_timeout_s))
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, TimeoutError) as exc:
        logger.warning("回执投递失败，已落 outbox 待重试：%s", exc)
        path = _save_outbox(receipt, settings, str(exc)[:300])
        return {"status": "queued", "channel": "http", "error": str(exc)[:300], "outbox_file": str(path)}
    _append_sent(receipt, settings)
    return {"status": "sent", "channel": "http"}


def list_outbox(settings: Settings | None = None) -> list[dict[str, Any]]:
    settings = settings or get_settings()
    _, outbox = _dirs(settings)
    items: list[dict[str, Any]] = []
    for path in sorted(outbox.glob("*.json")):
        try:
            items.append(json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            continue
    return items


def outbox_status(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    root, _ = _dirs(settings)
    sent = 0
    sent_path = root / _SENT
    if sent_path.exists():
        sent = sum(1 for line in sent_path.read_text(encoding="utf-8").splitlines() if line.strip())
    items = list_outbox(settings)
    return {
        "channel": "http" if (settings.receipt_url or "").strip() else "local",
        "receipt_url": settings.receipt_url,
        "pending": len(items),
        "sent": sent,
        "items": items[-20:],
    }


def flush(settings: Settings | None = None, *, limit: int = 50) -> dict[str, Any]:
    """重试 outbox 里的回执（仅在配置了 receipt_url 时才有意义）。"""

    settings = settings or get_settings()
    url = (settings.receipt_url or "").strip()
    if not url:
        return {"status": "local_only", "sent": 0, "failed": 0, "remaining": len(list_outbox(settings))}

    _, outbox = _dirs(settings)
    sent = 0
    failed = 0
    for path in sorted(outbox.glob("*.json"))[: max(1, limit)]:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            path.unlink(missing_ok=True)
            continue
        payload = {key: value for key, value in record.items() if key not in {"queued_at", "attempts", "last_error"}}
        try:
            _post(payload, url, float(settings.receipt_timeout_s))
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, TimeoutError) as exc:
            failed += 1
            record["attempts"] = int(record.get("attempts") or 0) + 1
            record["last_error"] = str(exc)[:300]
            path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            continue
        _append_sent(payload, settings)
        path.unlink(missing_ok=True)
        sent += 1

    return {"status": "ok", "sent": sent, "failed": failed, "remaining": len(list_outbox(settings))}
