"""知识包交付层测试（M1）：构建 / 签名 / 校验 / 导入 / 回滚 / 绑定。

约定：与其他测试一致，用 `asyncio.run(...)` 调异步函数，不引入 pytest-asyncio 配置。
向量化用 hashing、向量库用 simple —— 不加载模型、不联网，单测秒级。
"""

from __future__ import annotations

import asyncio
import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.packaging import (  # noqa: E402
    MANIFEST_NAME,
    SIGNATURE_NAME,
    PackageError,
    build_package,
    generate_keypair,
    install_package,
    installed_versions,
    package_status,
    rollback_to,
    verify_binding,
    verify_package_file,
)
from backend.setting import Settings  # noqa: E402

_DOC_TEMPLATE = """---
doc_title: 刻蚀设备维护手册
version: V3.2
category: 设备维护
device_model: Etcher-A
---

<!-- page: 1 -->

## 1.1 气体管路检查

每 4000 运行小时检查一次气体管路接头，发现泄漏须立即更换密封件。

<!-- page: 2 -->

## 1.2 腔体清洁

每次开腔后清洁腔体，记录清洁时间与负责人。
"""


@pytest.fixture()
def env(tmp_path: Path):
    """隔离环境：临时目录 + hashing 向量化 + 自签名密钥。"""

    keys = tmp_path / "keys"
    generate_keypair(keys / "private.pem", keys / "public.pem")
    settings = Settings(  # type: ignore[call-arg]
        package_dir=tmp_path / "packages",
        chroma_dir=tmp_path / "chroma",
        package_public_key=keys / "public.pem",
        package_private_key=keys / "private.pem",
        package_strict=True,
        device_models=["Etcher-A"],
        device_id="test-device",
        receipt_dir=tmp_path / "receipts",
        receipt_url="",
        embedding_provider="hashing",
        vector_backend="simple",
        app_version="0.1.0",
    )
    Path(settings.package_dir).mkdir(parents=True, exist_ok=True)

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "etch.md").write_text(_DOC_TEMPLATE, encoding="utf-8")
    (docs / "safety.md").write_text(
        _DOC_TEMPLATE.replace("刻蚀设备维护手册", "安全作业标准").replace("## 1.1", "## 2.1"),
        encoding="utf-8",
    )
    return {"settings": settings, "docs": docs, "keys": keys, "tmp": tmp_path}


def _build(env, *, version="2026.11.1", docs=None, devices=("Etcher-A",), **kwargs):
    return build_package(
        docs or env["docs"],
        env["tmp"] / "dist",
        version=version,
        private_key=env["keys"] / "private.pem",
        applicable_devices=list(devices),
        summary="测试包",
        **kwargs,
    )


def _rewrite_zip(src: Path, dst: Path, *, drop: str = "", mutate: str = "", extra: bool = False) -> None:
    with zipfile.ZipFile(src) as archive:
        members = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members:
            if name == drop:
                continue
            if name == mutate:
                data = data[:-1] + bytes([data[-1] ^ 0xFF])
            archive.writestr(name, data)
        if extra:
            archive.writestr("docs/extra.md", b"unlisted")


# --------------------------------------------------------------------------- #
# 构建与签名
# --------------------------------------------------------------------------- #


def test_build_is_reproducible(env):
    first = _build(env)
    second = _build(env)
    assert first.path.read_bytes() == second.path.read_bytes()
    assert first.manifest.package_id == second.manifest.package_id


def test_manifest_contains_files_and_hash(env):
    result = _build(env)
    manifest = result.manifest
    assert manifest.document_count == 2
    assert manifest.applicable_devices == ["Etcher-A"]
    assert {entry.path for entry in manifest.files} == {"docs/etch.md", "docs/safety.md"}
    assert all(len(entry.sha256) == 64 for entry in manifest.files)
    assert manifest.package_id.startswith("pkg-")


def test_package_contains_manifest_signature_and_changelog(env):
    result = _build(env)
    with zipfile.ZipFile(result.path) as archive:
        names = set(archive.namelist())
    assert {MANIFEST_NAME, SIGNATURE_NAME, "CHANGELOG.md"} <= names
    assert "docs/etch.md" in names


def test_verify_passes_and_reports_signature(env):
    result = _build(env)
    verified = verify_package_file(
        result.path, public_key=env["keys"] / "public.pem", device_models=["Etcher-A"]
    )
    assert verified.signature_verified is True
    assert verified.manifest.package_id == result.manifest.package_id


def test_tampered_document_is_rejected(env):
    result = _build(env)
    bad = env["tmp"] / "bad-doc.zip"
    _rewrite_zip(result.path, bad, mutate="docs/etch.md")
    with pytest.raises(PackageError) as info:
        verify_package_file(bad, public_key=env["keys"] / "public.pem")
    assert info.value.code == "PACKAGE_HASH_MISMATCH"


def test_tampered_signature_is_rejected(env):
    result = _build(env)
    bad = env["tmp"] / "bad-sig.zip"
    _rewrite_zip(result.path, bad, mutate=SIGNATURE_NAME)
    with pytest.raises(PackageError) as info:
        verify_package_file(bad, public_key=env["keys"] / "public.pem")
    assert info.value.code == "PACKAGE_INVALID_SIGNATURE"


def test_missing_signature_is_rejected_in_strict_mode(env):
    result = _build(env)
    bad = env["tmp"] / "unsigned.zip"
    _rewrite_zip(result.path, bad, drop=SIGNATURE_NAME)
    with pytest.raises(PackageError) as info:
        verify_package_file(bad, public_key=env["keys"] / "public.pem")
    assert info.value.code == "PACKAGE_INVALID_SIGNATURE"


def test_device_mismatch_is_rejected(env):
    result = _build(env)
    with pytest.raises(PackageError) as info:
        verify_package_file(result.path, public_key=env["keys"] / "public.pem", device_models=["CVD-200"])
    assert info.value.code == "PACKAGE_DEVICE_MISMATCH"


def test_min_app_version_is_enforced(env):
    result = build_package(
        env["docs"],
        env["tmp"] / "dist",
        version="2026.11.9",
        private_key=env["keys"] / "private.pem",
        min_app_version="9.9.9",
    )
    with pytest.raises(PackageError) as info:
        verify_package_file(
            result.path, public_key=env["keys"] / "public.pem", app_version="0.1.0"
        )
    assert info.value.code == "PACKAGE_APP_TOO_OLD"


def test_unlisted_file_is_rejected(env):
    result = _build(env)
    bad = env["tmp"] / "extra.zip"
    _rewrite_zip(result.path, bad, extra=True)
    with pytest.raises(PackageError) as info:
        verify_package_file(bad, public_key=env["keys"] / "public.pem")
    assert info.value.code == "PACKAGE_UNEXPECTED_FILE"


def test_zip_slip_is_rejected(env):
    result = _build(env)
    bad = env["tmp"] / "slip.zip"
    with zipfile.ZipFile(result.path) as archive:
        members = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    with zipfile.ZipFile(bad, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
        archive.writestr("../../evil.md", b"x")
    with pytest.raises(PackageError) as info:
        verify_package_file(bad, public_key=env["keys"] / "public.pem")
    assert info.value.code == "PACKAGE_UNSAFE_PATH"


# --------------------------------------------------------------------------- #
# 安装 / 激活 / 回滚 / 审计
# --------------------------------------------------------------------------- #


def test_install_builds_index_with_package_metadata(env):
    result = _build(env)
    settings = env["settings"]
    outcome = asyncio.run(install_package(result.path, settings=settings, activate=True))

    assert outcome["chunks"] > 0
    manifest = json.loads((Path(settings.chroma_dir) / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["package_id"] == result.manifest.package_id
    assert manifest["package_version"] == "2026.11.1"
    binding = verify_binding(settings)
    assert binding["ok"] is True
    assert binding["active"]["version"] == "2026.11.1"


def test_install_same_package_twice_conflicts(env):
    result = _build(env)
    settings = env["settings"]
    asyncio.run(install_package(result.path, settings=settings, build_index=False))
    with pytest.raises(PackageError) as info:
        asyncio.run(install_package(result.path, settings=settings, build_index=False))
    assert info.value.code == "PACKAGE_VERSION_EXISTS"


def test_rollback_restores_previous_version(env):
    settings = env["settings"]
    v1 = _build(env, version="2026.11.1")
    first = asyncio.run(install_package(v1.path, settings=settings, activate=True))

    docs_v2 = env["tmp"] / "docs_v2"
    import shutil

    shutil.copytree(env["docs"], docs_v2)
    target = docs_v2 / "etch.md"
    target.write_text(target.read_text(encoding="utf-8") + "\n\n新增一段。\n", encoding="utf-8")
    v2 = _build(env, version="2026.11.2", docs=docs_v2)
    second = asyncio.run(install_package(v2.path, settings=settings, activate=True))

    assert second["chunks"] >= first["chunks"]
    assert package_status(settings)["binding"]["active"]["version"] == "2026.11.2"

    result = rollback_to(v1.manifest.package_id, settings=settings)
    assert result["active_version"] == "2026.11.1"
    status = package_status(settings)
    assert status["binding"]["ok"] is True
    assert status["binding"]["index"]["n_chunks"] == first["chunks"]


def test_binding_detects_pointer_tampering(env):
    settings = env["settings"]
    result = _build(env)
    asyncio.run(install_package(result.path, settings=settings, activate=True))

    active_file = Path(settings.package_dir) / "active.json"
    payload = json.loads(active_file.read_text(encoding="utf-8"))
    payload["package_id"] = "pkg-000000000000"
    active_file.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PackageError) as info:
        verify_binding(settings)
    assert info.value.code == "PACKAGE_INDEX_MISMATCH"


def test_audit_records_install_and_rollback(env):
    settings = env["settings"]
    v1 = _build(env, version="2026.11.1")
    v2 = _build(env, version="2026.11.2")
    asyncio.run(install_package(v1.path, settings=settings, activate=True))
    asyncio.run(install_package(v2.path, settings=settings, activate=True))
    rollback_to(v1.manifest.package_id, settings=settings)

    audit = Path(settings.package_dir) / "audit.jsonl"
    rows = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]
    actions = [row["action"] for row in rows]
    assert "install" in actions
    assert any(action in {"rollback", "activate"} for action in actions)
    assert all(row["at"] for row in rows)


def test_installed_versions_marks_active(env):
    settings = env["settings"]
    result = _build(env)
    asyncio.run(install_package(result.path, settings=settings, activate=True))
    versions = installed_versions(settings)
    assert len(versions) == 1
    assert versions[0]["package_id"] == result.manifest.package_id
    assert versions[0]["active"] is True

def test_package_routes_registered():
    from backend.routers import api_router

    paths = {route.path for route in api_router.routes}
    assert "/admin/package" in paths
    assert "/admin/package/import" in paths
    assert "/admin/package/rollback" in paths
    assert "/admin/package/history" in paths
    assert "/admin/package/jobs/{job_id}" in paths

# --------------------------------------------------------------------------- #
# 延迟激活：服务运行中目录被占用时，登记待生效，重启时应用
# --------------------------------------------------------------------------- #


def test_deferred_activation_when_index_locked(env, monkeypatch):
    from backend.packaging import apply_pending_activation, pending_activation
    from backend.packaging import installer as installer_mod

    settings = env["settings"]
    v1 = _build(env, version="2026.11.1")
    v2 = _build(env, version="2026.11.2")
    asyncio.run(install_package(v1.path, settings=settings, activate=True))
    asyncio.run(install_package(v2.path, settings=settings, activate=False))

    # 模拟 Windows 上服务占用索引目录：目录切换直接抛 OSError
    def _boom(*_args, **_kwargs):
        raise OSError("目录被占用")

    monkeypatch.setattr(installer_mod, "_swap_index_dirs", _boom)

    result = installer_mod.activate_version(
        v2.manifest.package_id, settings=settings, defer_on_lock=True
    )
    assert result["pending_restart"] is True
    pending = pending_activation(settings)
    assert pending["package_id"] == v2.manifest.package_id
    # 当前生效版本没有被改动
    assert package_status(settings)["binding"]["active"]["version"] == "2026.11.1"

    # 启动流程应用待生效切换（此时目录已释放）
    monkeypatch.undo()
    applied = apply_pending_activation(settings)
    assert applied is not None
    assert package_status(settings)["binding"]["active"]["version"] == "2026.11.2"
    assert pending_activation(settings) == {}

# --------------------------------------------------------------------------- #
# M2：多机型矩阵 / 灰度范围 / 安全通告
# --------------------------------------------------------------------------- #


def test_device_matrix_indexes_only_applicable_docs(env):
    """本机 Etcher-A：只索引 Etcher-A 与通用文档，CVD 文档跳过并计数。"""

    docs = env["tmp"] / "docs_multi"
    import shutil

    shutil.copytree(env["docs"], docs)
    (docs / "cvd.md").write_text(
        _DOC_TEMPLATE.replace("刻蚀设备维护手册", "CVD 工艺规范").replace(
            "device_model: Etcher-A", "device_model: CVD-200"
        ).replace("## 1.1", "## 3.1"),
        encoding="utf-8",
    )

    result = _build(env, docs=docs)
    outcome = asyncio.run(
        install_package(
            result.path,
            settings=env["settings"],
            activate=True,
            index_devices=["Etcher-A"],
        )
    )
    assert outcome["indexed_docs"] == 2
    assert outcome["skipped_docs"] == 1
    # 索引里只有 2 篇的切片
    manifest = json.loads(
        (Path(env["settings"].chroma_dir) / MANIFEST_NAME).read_text(encoding="utf-8")
    )
    assert "CVD 工艺规范" not in (manifest.get("documents") or [])


def test_activation_scope_rejects_out_of_batch_machine(env):
    settings = env["settings"]  # 本机 Etcher-A
    result = _build(env)
    asyncio.run(install_package(result.path, settings=settings))
    with pytest.raises(PackageError) as info:
        from backend.packaging import activate_version

        activate_version(result.manifest.package_id, settings=settings, scope_devices=["CVD-200"])
    assert info.value.code == "PACKAGE_SCOPE_MISMATCH"


def test_activation_scope_allows_in_batch_and_is_bound(env):
    from backend.packaging import activate_version

    settings = env["settings"]
    result = _build(env)
    asyncio.run(install_package(result.path, settings=settings))
    out = activate_version(
        result.manifest.package_id, settings=settings, scope_devices=["Etcher-A", "CVD-200"]
    )
    assert out["scope"] == ["Etcher-A", "CVD-200"]
    binding = verify_binding(settings)
    assert binding["ok"] is True
    assert binding["active"]["scope"]["device_models"] == ["Etcher-A", "CVD-200"]

    # 篡改批次 → 绑定自检必须发现
    active_file = Path(settings.package_dir) / "active.json"
    payload = json.loads(active_file.read_text(encoding="utf-8"))
    payload["scope"] = {"device_models": ["CVD-200"]}
    active_file.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(PackageError) as info:
        verify_binding(settings)
    assert info.value.code == "PACKAGE_SCOPE_MISMATCH"


def test_security_notice_requires_acknowledgement(env):
    from backend.packaging import ack_notice

    settings = env["settings"]
    result = _build(
        env,
        severity="security",
        notice="安全作业标准 V1.1 已更新，涉及上锁挂牌顺序，请全体人员知悉。",
    )
    asyncio.run(install_package(result.path, settings=settings, activate=True))

    status = package_status(settings)
    notice = status["notice"]
    assert notice["severity"] == "security"
    assert notice["acknowledged"] is False
    assert "上锁挂牌" in notice["text"]

    ack = ack_notice(operator="alice", settings=settings, note="已转达班组")
    assert ack["acknowledged"] is True and ack["acknowledged_by"] == "alice"

    status = package_status(settings)
    assert status["notice"]["acknowledged"] is True
    assert status["notice"]["acknowledged_by"] == "alice"

    audit = Path(settings.package_dir) / "audit.jsonl"
    rows = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]
    assert any(row["action"] == "notice_ack" for row in rows)


def test_normal_package_needs_no_acknowledgement(env):
    settings = env["settings"]
    result = _build(env)
    asyncio.run(install_package(result.path, settings=settings, activate=True))
    status = package_status(settings)
    assert status["notice"]["severity"] == "normal"
    assert status["notice"]["acknowledged"] is True

def _publish(source: Path, package, version: str, *, sha: str | None = None) -> None:
    """把包放进发布源目录并写 latest.json。"""

    import shutil

    from backend.packaging import sha256_file

    source.mkdir(parents=True, exist_ok=True)
    target = source / package.path.name
    shutil.copy(package.path, target)
    payload = {
        "schema_version": "1.0",
        "latest": {
            "version": version,
            "file": package.path.name,
            "sha256": sha or sha256_file(target),
        },
    }
    (source / "latest.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_sync_installs_newer_and_skips_same(env, tmp_path):
    from backend.packaging import sync_package

    settings = env["settings"]
    source = tmp_path / "release"

    v1 = _build(env, version="2026.11.1")
    _publish(source, v1, "2026.11.1")
    first = sync_package(str(source), settings=settings, activate=True)
    assert first["status"] == "installed"
    assert first["version"] == "2026.11.1"

    again = sync_package(str(source), settings=settings, activate=True)
    assert again["status"] == "up_to_date"

    docs2 = tmp_path / "docs_sync"
    import shutil as _shutil

    _shutil.copytree(env["docs"], docs2)
    target_doc = docs2 / "etch.md"
    target_doc.write_text(target_doc.read_text(encoding="utf-8") + "\n\n补充一段。\n", encoding="utf-8")
    v2 = _build(env, version="2026.11.2", docs=docs2)
    _publish(source, v2, "2026.11.2")
    upgraded = sync_package(str(source), settings=settings, activate=True)
    assert upgraded["status"] == "installed"
    assert upgraded["version"] == "2026.11.2"
    assert package_status(settings)["binding"]["active"]["version"] == "2026.11.2"


def test_sync_rejects_hash_mismatch(env, tmp_path):
    from backend.packaging import sync_package

    settings = env["settings"]
    source = tmp_path / "release_bad"
    v1 = _build(env, version="2026.11.9")
    _publish(source, v1, "2026.11.9", sha="0" * 64)
    with pytest.raises(PackageError) as info:
        sync_package(str(source), settings=settings, activate=True)
    assert info.value.code == "SYNC_HASH_MISMATCH"

# --------------------------------------------------------------------------- #
# M3：回执闭环 / 卸载 / 按比例灰度
# --------------------------------------------------------------------------- #


def test_percentage_scope_zero_blocks_and_hundred_allows(env):
    from backend.packaging import activate_version

    settings = env["settings"]
    result = _build(env)
    asyncio.run(install_package(result.path, settings=settings))

    with pytest.raises(PackageError) as info:
        activate_version(result.manifest.package_id, settings=settings, scope_percentage=0)
    assert info.value.code == "PACKAGE_SCOPE_MISMATCH"

    out = activate_version(result.manifest.package_id, settings=settings, scope_percentage=100)
    assert out["scope_percentage"] == 100
    binding = verify_binding(settings)
    assert binding["ok"] is True
    assert binding["active"]["scope"]["percentage"] == 100


def test_percentage_bucket_is_deterministic():
    from backend.packaging.installer import _scope_allows

    settings = Settings(  # type: ignore[call-arg]
        device_id="machine-42",
        device_models=["Etcher-A"],
        embedding_provider="hashing",
        vector_backend="simple",
    )
    first = _scope_allows({"percentage": 50}, "pkg-abc", settings)[0]
    second = _scope_allows({"percentage": 50}, "pkg-abc", settings)[0]
    assert first == second, "同一设备 + 同一包必须落在同一个桶"


def test_uninstall_non_active_version(env):
    from backend.packaging import uninstall_version

    settings = env["settings"]
    v1 = _build(env, version="2026.12.1")
    v2 = _build(env, version="2026.12.2")
    asyncio.run(install_package(v1.path, settings=settings, activate=True))
    asyncio.run(install_package(v2.path, settings=settings, activate=False))

    result = uninstall_version(v2.manifest.package_id, settings=settings)
    assert result["version"] == "2026.12.2"
    versions = installed_versions(settings)
    assert [item["version"] for item in versions] == ["2026.12.1"]

    audit = Path(settings.package_dir) / "audit.jsonl"
    rows = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]
    assert any(row["action"] == "uninstall" for row in rows)

    # 生效版本不许卸载
    with pytest.raises(PackageError) as info:
        uninstall_version(v1.manifest.package_id, settings=settings)
    assert info.value.code == "PACKAGE_ACTIVE"


def test_ack_writes_receipt_to_outbox(env):
    settings = env["settings"]
    result = _build(env, severity="security", notice="安全通告：请知悉。")
    asyncio.run(install_package(result.path, settings=settings, activate=True))

    from backend.packaging import ack_notice, outbox_status

    ack = ack_notice(operator="alice", settings=settings, note="已转达")
    receipt = ack["receipt"]
    assert receipt["status"] == "queued" and receipt["channel"] == "local"
    status = outbox_status(settings)
    assert status["pending"] == 1
    assert status["items"][0]["acknowledged_by"] == "alice"
    assert status["items"][0]["package_id"] == result.manifest.package_id
    assert Path(receipt["outbox_file"]).is_file()


def test_receipt_http_delivery_and_flush(env):
    import http.server
    import threading

    settings = env["settings"]
    received: list[dict] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            received.append(json.loads(body.decode("utf-8")))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):  # noqa: D401 - 静默
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        settings.receipt_url = f"http://127.0.0.1:{server.server_port}/receipt"
        result = _build(env, version="2026.12.9", severity="security", notice="安全通告")
        asyncio.run(install_package(result.path, settings=settings, activate=True))
        from backend.packaging import ack_notice

        ack = ack_notice(operator="bob", settings=settings)
        assert ack["receipt"]["status"] == "sent"
        assert received and received[-1]["acknowledged_by"] == "bob"
        assert received[-1]["receipt_id"]

        # 失败入队 -> 地址恢复后 flush
        settings.receipt_url = "http://127.0.0.1:9/receipt"
        from backend.packaging import deliver_receipt, flush_receipts

        queued = deliver_receipt(
            {"receipt_id": "manual-1", "type": "notice_ack", "version": "x"}, settings=settings
        )
        assert queued["status"] == "queued"
        settings.receipt_url = f"http://127.0.0.1:{server.server_port}/receipt"
        flushed = flush_receipts(settings)
        assert flushed["sent"] == 1 and flushed["remaining"] == 0
        assert any(item.get("receipt_id") == "manual-1" for item in received)
    finally:
        server.shutdown()
        server.server_close()

