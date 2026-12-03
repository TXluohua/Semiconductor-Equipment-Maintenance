"""设备面板：台账、故障记忆、申报/返厂权限、转人工、OEM 隔离。"""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import db  # noqa: E402
from backend.main import create_app  # noqa: E402
from backend.services import device_service  # noqa: E402
from backend.setting import get_settings  # noqa: E402


@pytest.fixture()
def client() -> TestClient:
    asyncio.run(db.init_db())
    return TestClient(create_app())


def _device_no() -> str:
    return f"T-{uuid.uuid4().hex[:8].upper()}"


def test_device_lifecycle(client: TestClient):
    device_no = _device_no()
    created = client.post(
        "/api/devices",
        json={"device_no": device_no, "model": "Etcher-A", "site": "测试厂"},
        headers={"X-User-Role": "admin"},
    )
    assert created.status_code == 201
    assert created.json()["device_no"] == device_no

    listed = client.get("/api/devices", headers={"X-User-Role": "engineer"})
    assert listed.status_code == 200
    assert any(item["device_no"] == device_no for item in listed.json()["items"])

    summary = client.get(f"/api/devices/{device_no}/summary", headers={"X-User-Role": "engineer"})
    assert summary.status_code == 200
    assert summary.json()["faults"] == []


def test_report_and_return_require_admin(client: TestClient):
    device_no = _device_no()
    client.post(
        "/api/devices",
        json={"device_no": device_no},
        headers={"X-User-Role": "admin"},
    )

    denied = client.post(
        f"/api/devices/{device_no}/report",
        json={"note": "漏气"},
        headers={"X-User-Role": "engineer"},
    )
    assert denied.status_code == 403

    reported = client.post(
        f"/api/devices/{device_no}/report",
        json={"note": "漏气"},
        headers={"X-User-Role": "admin"},
    )
    assert reported.status_code == 200

    returned = client.post(
        f"/api/devices/{device_no}/return",
        json={"note": "返厂"},
        headers={"X-User-Role": "admin"},
    )
    assert returned.status_code == 200
    assert returned.json()["device"]["status"] == "repair"


def test_handoff_creates_ticket(client: TestClient):
    device_no = _device_no()
    client.post(
        "/api/devices",
        json={"device_no": device_no},
        headers={"X-User-Role": "admin"},
    )
    result = client.post(
        f"/api/devices/{device_no}/handoff",
        json={"device_no": device_no, "question": "真空度异常"},
        headers={"X-User-Role": "engineer"},
    )
    assert result.status_code == 200
    assert result.json()["ticket_no"].startswith("HO-")


def test_oem_cannot_use_device_panel(client: TestClient):
    settings = get_settings()
    saved = settings.system_role
    settings.system_role = "oem"
    try:
        response = client.get("/api/devices", headers={"X-User-Role": "admin"})
        assert response.status_code == 403
        assert response.json()["code"] == "DEVICE_PANEL_OEM"
    finally:
        settings.system_role = saved


def test_fault_memory_and_recurrence(client: TestClient):
    device_no = _device_no()
    client.post(
        "/api/devices",
        json={"device_no": device_no},
        headers={"X-User-Role": "admin"},
    )
    asyncio.run(
        device_service.record_fault(
            device_no, kind="qa", question="腔体真空度异常", recorded_by="tester"
        )
    )
    asyncio.run(
        device_service.record_fault(
            device_no, kind="qa", question="腔体真空度异常", recorded_by="tester"
        )
    )
    summary = client.get(f"/api/devices/{device_no}/summary", headers={"X-User-Role": "admin"}).json()
    assert len(summary["faults"]) == 2
    assert summary["recurrence"] is not None
    assert summary["recurrence"]["score"] >= 0.45
