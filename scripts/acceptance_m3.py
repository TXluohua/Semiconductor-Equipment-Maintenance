#!/usr/bin/env python
"""M3 验收：通告回执闭环 / 卸载 / 按比例灰度。

用法
    .venv/bin/python scripts/acceptance_m3.py

全部在临时目录跑；回执的 HTTP 用本地临时服务模拟原厂接收端。

验收项
    1 回执-本地队列   未配置回执地址时，确认后回执落 outbox
    2 回执-内容       回执含版本/操作人/设备标识/回执 ID
    3 回执-投递       配置地址后 flush 把待发回执发出去，队列清空
    4 回执-失败重试   地址不可达时保持待发，恢复后 flush 成功
    5 卸载-非生效     删除历史版本目录并留审计
    6 卸载-生效拒绝   当前生效版本不允许卸载
    7 比例灰度-0%     拒绝激活
    8 比例灰度-100%   激活成功且写入 active.json
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import http.server
import json
import shutil
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

from backend.packaging import (  # noqa: E402
    PackageError,
    ack_notice,
    activate_version,
    build_package,
    deliver_receipt,
    flush_receipts,
    generate_keypair,
    install_package,
    installed_versions,
    outbox_status,
    package_status,
    uninstall_version,
    verify_binding,
)
from backend.setting import Settings  # noqa: E402

_DOC = """---
doc_title: {title}
version: V1.0
category: 设备维护
device_model: Etcher-A
---

<!-- page: 1 -->

## 1.1 检查项

每 4000 运行小时检查一次气体管路，发现泄漏须立即更换同规格密封件，并在维护记录中登记更换时间与责任人。

## 1.2 安全要求

作业前必须完成上锁挂牌（LOTO）并确认残余压力为零，严禁在带压状态下拆卸管路或更换密封件。
"""


@dataclass
class Row:
    name: str
    expected: str
    actual: str
    ok: bool


ROWS: list[Row] = []


def record(name: str, expected: str, actual: str, ok: bool) -> None:
    ROWS.append(Row(name, expected, actual, ok))


class Receiver:
    """本地模拟原厂回执接收端。"""

    def __init__(self) -> None:
        self.items: list[dict] = []
        receiver = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                try:
                    receiver.items.append(json.loads(body.decode("utf-8")))
                except json.JSONDecodeError:
                    receiver.items.append({"raw": body[:200].decode("utf-8", "replace")})
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_args):
                return

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/receipt"

    def __enter__(self) -> "Receiver":
        self.thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.server.shutdown()
        self.server.server_close()


def env_settings(work: Path) -> tuple[Settings, Path]:
    keys = work / "keys"
    generate_keypair(keys / "private.pem", keys / "public.pem")
    settings = Settings(  # type: ignore[call-arg]
        package_dir=work / "packages",
        chroma_dir=work / "chroma",
        package_public_key=keys / "public.pem",
        package_private_key=keys / "private.pem",
        package_strict=True,
        device_models=["Etcher-A"],
        device_id="acceptance-device",
        receipt_dir=work / "receipts",
        receipt_url="",
        embedding_provider="hashing",
        vector_backend="simple",
        app_version="0.1.0",
    )
    (work / "packages").mkdir(parents=True, exist_ok=True)
    return settings, keys


def make_docs(base: Path, name: str = "etch") -> Path:
    base.mkdir(parents=True, exist_ok=True)
    (base / f"{name}.md").write_text(
        _DOC.format(title="刻蚀设备维护手册"), encoding="utf-8"
    )
    return base


def build(docs: Path, out: Path, key: Path, version: str, **kwargs):
    return build_package(
        docs,
        out,
        version=version,
        private_key=key,
        applicable_devices=["Etcher-A"],
        **kwargs,
    )


async def run(work: Path) -> None:
    settings, keys = env_settings(work)
    out = work / "dist"
    docs = make_docs(work / "docs")

    # ---- 1/2. 本地 outbox ----
    sec = build(
        docs,
        out,
        keys / "private.pem",
        "2026.12.10",
        severity="security",
        notice="安全作业标准 V1.1 更新：请全体人员知悉。",
    )
    await install_package(sec.path, settings=settings, activate=True)
    ack = ack_notice(operator="acceptance", settings=settings, note="已转达")
    receipt = ack.get("receipt") or {}
    status = outbox_status(settings)
    record(
        "1 回执-本地队列",
        "未配置地址时落 outbox",
        f"status={receipt.get('status')} pending={status['pending']}",
        receipt.get("status") == "queued" and status["pending"] == 1,
    )
    item = (status.get("items") or [{}])[0]
    record(
        "2 回执-内容",
        "含版本/操作人/设备/回执 ID",
        f"v={item.get('version')} by={item.get('acknowledged_by')} dev={item.get('device_id')}",
        item.get("version") == "2026.12.10"
        and item.get("acknowledged_by") == "acceptance"
        and item.get("device_id") == "acceptance-device"
        and bool(item.get("receipt_id")),
    )

    # ---- 3. 投递 + 清空队列 ----
    with Receiver() as receiver:
        settings.receipt_url = receiver.url
        flushed = flush_receipts(settings)
        remaining = outbox_status(settings)["pending"]
        record(
            "3 回执-投递",
            "flush 发送成功且队列清空",
            f"sent={flushed['sent']} remaining={remaining}",
            flushed["sent"] == 1 and remaining == 0 and len(receiver.items) == 1,
        )

        # ---- 4. 失败重试 ----
        settings.receipt_url = "http://127.0.0.1:9/receipt"
        queued = deliver_receipt(
            {"receipt_id": "retry-1", "type": "notice_ack", "version": "x"}, settings=settings
        )
        pending_after_fail = outbox_status(settings)["pending"]
        settings.receipt_url = receiver.url
        retried = flush_receipts(settings)
        record(
            "4 回执-失败重试",
            "失败入队，恢复后重发成功",
            f"queued={queued['status']} pending={pending_after_fail} sent={retried['sent']}",
            queued["status"] == "queued"
            and pending_after_fail == 1
            and retried["sent"] == 1
            and any(item.get("receipt_id") == "retry-1" for item in receiver.items),
        )

    # ---- 5/6. 卸载 ----
    v2 = build(docs, out, keys / "private.pem", "2026.12.11")
    await install_package(v2.path, settings=settings, activate=False)
    removed = uninstall_version(v2.manifest.package_id, settings=settings)
    versions = [item["version"] for item in installed_versions(settings)]
    audit = Path(settings.package_dir) / "audit.jsonl"
    rows = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]
    record(
        "5 卸载-非生效",
        "目录删除并留审计",
        f"removed={removed['version']} installed={versions}",
        removed["version"] == "2026.12.11"
        and "2026.12.11" not in versions
        and any(row["action"] == "uninstall" for row in rows),
    )
    try:
        uninstall_version(sec.manifest.package_id, settings=settings)
        record("6 卸载-生效拒绝", "PACKAGE_ACTIVE", "未抛错", False)
    except PackageError as exc:
        record("6 卸载-生效拒绝", "PACKAGE_ACTIVE", exc.code, exc.code == "PACKAGE_ACTIVE")

    # ---- 7/8. 比例灰度 ----
    v3 = build(docs, out, keys / "private.pem", "2026.12.12")
    await install_package(v3.path, settings=settings, activate=False)
    try:
        activate_version(v3.manifest.package_id, settings=settings, scope_percentage=0)
        record("7 比例灰度-0%", "PACKAGE_SCOPE_MISMATCH", "未抛错", False)
    except PackageError as exc:
        record("7 比例灰度-0%", "PACKAGE_SCOPE_MISMATCH", exc.code, exc.code == "PACKAGE_SCOPE_MISMATCH")

    activated = activate_version(v3.manifest.package_id, settings=settings, scope_percentage=100)
    binding = verify_binding(settings)
    record(
        "8 比例灰度-100%",
        "激活成功且绑定通过",
        f"pct={activated.get('scope_percentage')} binding={binding['ok']}",
        activated.get("scope_percentage") == 100
        and binding["ok"]
        and binding["active"]["scope"]["percentage"] == 100
        and package_status(settings)["binding"]["active"]["version"] == "2026.12.12",
    )


def print_report() -> int:
    if not ROWS:
        print("没有任何验收项产生结果（脚本在第一步就失败了）")
        return 1
    width = max(len(row.name) for row in ROWS) + 2
    print()
    print("=" * 92)
    print(f"{'验收项'.ljust(width)} {'期望'.ljust(30)} {'实际'.ljust(36)} 结论")
    print("-" * 92)
    for row in ROWS:
        print(
            f"{row.name.ljust(width)} {row.expected[:28].ljust(30)} "
            f"{row.actual[:34].ljust(36)} {'PASS' if row.ok else 'FAIL'}"
        )
    print("=" * 92)
    failed = [row for row in ROWS if not row.ok]
    print(f"合计 {len(ROWS)} 项，通过 {len(ROWS) - len(failed)} 项，失败 {len(failed)} 项")
    if failed:
        print("失败项：" + "、".join(row.name for row in failed))
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M3 验收")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="m3-acceptance-"))
    print(f"临时工作目录：{work}")
    try:
        asyncio.run(run(work))
    finally:
        code = print_report()
        if args.keep:
            print(f"已保留：{work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
