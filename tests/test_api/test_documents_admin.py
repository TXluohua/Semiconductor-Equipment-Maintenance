"""管理页「文档列表 / 删除」测试。

覆盖：
    1. 列表按上传时间倒序、支持关键字过滤、total 正确；
    2. 删除**只允许 admin**（FR-11）：engineer 得到 403，不产生任何删除；
    3. 删除会清掉向量切片（按 doc_title + version 匹配内容哈希）、数据库行；
    4. 删不存在的文档返回 404 DOCUMENT_NOT_FOUND；
    5. 路由已注册（路径 / 方法）。

测试直接打 service 层（与仓库其它 service 测试一致），数据库用真实 SQLite，
插入的行带唯一标题前缀 `TEST-DOC-`，用例结束自行清理。
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Any, Awaitable

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import db  # noqa: E402
from backend.rag.ingest import Chunk  # noqa: E402
from backend.schemas import ServiceError  # noqa: E402
from backend.services import kb_service  # noqa: E402


def _title() -> str:
    return f"TEST-DOC-{uuid.uuid4().hex[:8]}"


def _run_db(scenario: Awaitable[Any]) -> Any:
    """init_db / 场景 / dispose 必须在同一个事件循环里。"""

    async def wrapper() -> Any:
        ok, detail = await db.init_db()
        assert ok, f"数据库不可用：{detail}"
        try:
            return await scenario
        finally:
            await db.dispose_db()

    return asyncio.run(wrapper())


async def _insert_document(*, title: str, version: str = "V1.0", status: str = "ready", n_chunks: int = 3) -> int:
    async with db.session_scope() as session:
        row = db.KbDocument(
            doc_title=title,
            version=version,
            category="设备维护",
            device_model="Etcher-A",
            uploader="tester",
            status=status,
            n_chunks=n_chunks,
        )
        session.add(row)
        await session.flush()
        return int(row.id)


async def _delete_row(doc_id: int) -> None:
    async with db.session_scope() as session:
        row = await session.get(db.KbDocument, doc_id)
        if row is not None:
            await session.delete(row)


# --------------------------------------------------------------------------- #
# 列表
# --------------------------------------------------------------------------- #


def test_list_documents_returns_inserted_row():
    title = _title()

    async def scenario() -> None:
        doc_id = await _insert_document(title=title)
        try:
            items, total = await kb_service.list_documents(q=title, limit=10)
            assert total == 1
            assert items[0]["doc_id"] == doc_id
            assert items[0]["doc_title"] == title
            assert items[0]["n_chunks"] == 3
            assert items[0]["status"] == "ready"
            assert items[0]["created_at"]
        finally:
            await _delete_row(doc_id)

    _run_db(scenario())


def test_list_documents_orders_desc_and_pages():
    title = _title()

    async def scenario() -> None:
        first = await _insert_document(title=f"{title}-a")
        second = await _insert_document(title=f"{title}-b")
        try:
            items, total = await kb_service.list_documents(q=title, limit=1, offset=0)
            assert total == 2
            assert len(items) == 1
            # 倒序：后插入的先出现
            assert items[0]["doc_id"] == second
            page2, _ = await kb_service.list_documents(q=title, limit=1, offset=1)
            assert page2[0]["doc_id"] == first
        finally:
            await _delete_row(first)
            await _delete_row(second)

    _run_db(scenario())


def test_list_documents_status_filter():
    title = _title()

    async def scenario() -> None:
        ready = await _insert_document(title=f"{title}-r", status="ready")
        failed = await _insert_document(title=f"{title}-f", status="failed")
        try:
            items, total = await kb_service.list_documents(q=title, status="failed")
            assert total == 1 and items[0]["doc_id"] == failed
        finally:
            await _delete_row(ready)
            await _delete_row(failed)

    _run_db(scenario())


# --------------------------------------------------------------------------- #
# 删除
# --------------------------------------------------------------------------- #


def test_delete_requires_admin():
    title = _title()

    async def scenario() -> None:
        doc_id = await _insert_document(title=title)
        try:
            with pytest.raises(ServiceError) as info:
                await kb_service.delete_document(doc_id, user_role="engineer")
            assert info.value.status_code == 403
            assert info.value.code == "PERMISSION_DENIED"
            # 未产生删除：行还在
            async with db.session_scope() as session:
                assert await session.get(db.KbDocument, doc_id) is not None
        finally:
            await _delete_row(doc_id)

    _run_db(scenario())


def test_delete_document_removes_row(monkeypatch):
    title = _title()

    class _FakeStore:
        def __init__(self) -> None:
            self.deleted: list[str] = []

        async def all_chunks(self) -> list[Chunk]:
            return [
                Chunk(
                    chunk_id="c1",
                    doc_id="doc-hash-1",
                    doc_title=title,
                    version="V1.0",
                    category="设备维护",
                    device_model="Etcher-A",
                    page=1,
                    section="1.1",
                    heading="气体管路检查",
                    index=0,
                    text="每 4000 运行小时更换过滤器。",
                    n_chars=16,
                    n_tokens=10,
                    source_path="",
                ),
                Chunk(
                    chunk_id="c2",
                    doc_id="doc-hash-1",
                    doc_title=title,
                    version="V1.0",
                    category="设备维护",
                    device_model="Etcher-A",
                    page=2,
                    section="1.2",
                    heading="腔体清洁",
                    index=1,
                    text="每次开腔后清洁腔体。",
                    n_chars=10,
                    n_tokens=8,
                    source_path="",
                ),
            ]

        async def delete_document(self, doc_hash: str) -> int:
            self.deleted.append(doc_hash)
            return 2

    fake = _FakeStore()

    async def _get_store() -> Any:
        return fake

    monkeypatch.setattr(kb_service, "get_store", _get_store)

    async def scenario() -> None:
        doc_id = await _insert_document(title=title)
        result = await kb_service.delete_document(doc_id, user_role="admin")
        assert result["removed_chunks"] == 2
        assert fake.deleted == ["doc-hash-1"]
        async with db.session_scope() as session:
            assert await session.get(db.KbDocument, doc_id) is None

    _run_db(scenario())


def test_delete_missing_document_returns_404():
    async def scenario() -> None:
        with pytest.raises(ServiceError) as info:
            await kb_service.delete_document(99999999, user_role="admin")
        assert info.value.code == "DOCUMENT_NOT_FOUND"

    _run_db(scenario())


# --------------------------------------------------------------------------- #
# 路由契约
# --------------------------------------------------------------------------- #


def test_admin_document_routes_registered():
    from backend.routers import api_router

    paths = {route.path for route in api_router.routes}
    assert "/admin/documents" in paths
    assert "/admin/documents/{doc_id}" in paths
