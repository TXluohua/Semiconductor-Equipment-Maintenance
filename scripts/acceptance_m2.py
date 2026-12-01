#!/usr/bin/env python
"""M2 验收：多机型矩阵 / 灰度批次 / 安全通告 / 同步。

用法
    .venv/bin/python scripts/acceptance_m2.py
    .venv/bin/python scripts/acceptance_m2.py --keep

全部在临时目录跑，不触碰 backend/data 下的真实索引与密钥。退出码 0 表示全部通过。

验收项
    1 多机型矩阵    只索引本机机型 + 通用文档，跳过数正确
    2 灰度批次      本机不在批次内 → 拒绝激活
    3 灰度生效      在批次内 → 激活，绑定自检通过，批次写入 active.json
    4 批次篡改      改 active.json 的批次 → 绑定自检报 PACKAGE_SCOPE_MISMATCH
    5 安全通告      导入 security 包 → 待确认；确认后 acknowledged=true 且留审计
    6 同步-新版本   源里版本更新 → 安装并激活
    7 同步-同版本   版本不新 → up_to_date，不重复安装
    8 同步-哈希不符 下载包哈希与 latest.json 不一致 → 拒绝
    9 可复现回归    同一批文档两次构建 zip 哈希一致
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
import sys
import tempfile
from dataclasses import dataclass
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
    generate_keypair,
    install_package,
    package_status,
    sha256_file,
    verify_binding,
)
from backend.setting import Settings  # noqa: E402

_DOC = """---
doc_title: {title}
version: V1.0
category: 设备维护
device_model: {device}
---

<!-- page: 1 -->

## 1.1 检查项

每 4000 运行小时检查一次{device}的气体管路，发现泄漏须立即更换同规格密封件，并在维护记录中登记更换时间与责任人。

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


def expect_error(code: str, fn, *, name: str, expected: str) -> None:
    try:
        fn()
    except PackageError as exc:
        record(name, expected, exc.code, exc.code == code)
        return
    record(name, expected, "未抛错", False)


def write_docs(base: Path, devices: dict[str, str]) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    for name, device in devices.items():
        (base / f"{name}.md").write_text(
            _DOC.format(title=f"{device} 维护手册", device=device), encoding="utf-8"
        )
    return base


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
        embedding_provider="hashing",
        vector_backend="simple",
        app_version="0.1.0",
    )
    (work / "packages").mkdir(parents=True, exist_ok=True)
    return settings, keys


def build(docs: Path, out: Path, key: Path, version: str, **kwargs):
    return build_package(
        docs,
        out,
        version=version,
        private_key=key,
        applicable_devices=kwargs.pop("devices", ["Etcher-A"]),
        **kwargs,
    )


async def run(work: Path) -> None:
    settings, keys = env_settings(work)
    out = work / "dist"

    # ---- 1. 多机型矩阵 ----
    multi = write_docs(work / "docs_multi", {"etch": "Etcher-A", "cvd": "CVD-200"})
    (multi / "common.md").write_text(
        _DOC.format(title="安全作业标准", device="通用").replace("## 1.1", "## 2.1"),
        encoding="utf-8",
    )
    v1 = build(multi, out, keys / "private.pem", "2026.12.1")
    first = await install_package(
        v1.path, settings=settings, activate=True, index_devices=["Etcher-A"]
    )
    record(
        "1 多机型矩阵",
        "只索引 Etcher-A + 通用，跳过 CVD",
        f"入库 {first['indexed_docs']} / 跳过 {first['skipped_docs']}",
        first["indexed_docs"] == 2 and first["skipped_docs"] == 1,
    )

    # ---- 2/3. 灰度 ----
    v2_docs = write_docs(work / "docs_v2", {"etch": "Etcher-A", "cvd": "CVD-200"})
    v2 = build(v2_docs, out, keys / "private.pem", "2026.12.2")
    await install_package(v2.path, settings=settings, activate=False)

    expect_error(
        "PACKAGE_SCOPE_MISMATCH",
        lambda: activate_version(
            v2.manifest.package_id, settings=settings, scope_devices=["CVD-200"]
        ),
        name="2 灰度批次外拒绝",
        expected="PACKAGE_SCOPE_MISMATCH",
    )

    activated = activate_version(
        v2.manifest.package_id, settings=settings, scope_devices=["Etcher-A"]
    )
    binding = verify_binding(settings)
    record(
        "3 灰度生效",
        "激活成功且批次写入 active.json",
        f"scope={activated.get('scope')} binding={binding['ok']}",
        activated.get("scope") == ["Etcher-A"]
        and binding["ok"]
        and binding["active"]["scope"]["device_models"] == ["Etcher-A"],
    )

    # ---- 4. 批次被篡改 ----
    active_file = Path(settings.package_dir) / "active.json"
    payload = json.loads(active_file.read_text(encoding="utf-8"))
    payload["scope"] = {"device_models": ["CVD-200"]}
    active_file.write_text(json.dumps(payload), encoding="utf-8")
    expect_error(
        "PACKAGE_SCOPE_MISMATCH",
        lambda: verify_binding(settings),
        name="4 批次篡改被发现",
        expected="PACKAGE_SCOPE_MISMATCH",
    )
    active_file.write_text(
        json.dumps(
            {
                **payload,
                "scope": {"device_models": ["Etcher-A"]},
            }
        ),
        encoding="utf-8",
    )

    # ---- 5. 安全通告 ----
    sec_docs = write_docs(work / "docs_sec", {"sec": "Etcher-A"})
    sec = build(
        sec_docs,
        out,
        keys / "private.pem",
        "2026.12.3",
        severity="security",
        notice="安全作业标准更新：上锁挂牌顺序调整，请全体人员知悉。",
    )
    await install_package(sec.path, settings=settings, activate=True)
    status = package_status(settings)
    pending = status["notice"]["severity"] == "security" and not status["notice"]["acknowledged"]
    ack_notice(operator="acceptance", settings=settings, note="已转达")
    status = package_status(settings)
    audit = Path(settings.package_dir) / "audit.jsonl"
    rows = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]
    record(
        "5 安全通告确认",
        "导入后待确认，确认后 acknowledged 且审计留痕",
        f"pending={pending} ack={status['notice']['acknowledged']} by={status['notice'].get('acknowledged_by')}",
        pending
        and status["notice"]["acknowledged"]
        and status["notice"].get("acknowledged_by") == "acceptance"
        and any(row["action"] == "notice_ack" for row in rows),
    )

    # ---- 6/7/8. 同步 ----
    from backend.packaging import sync_package_async

    source = work / "release"
    source.mkdir()

    def publish(pkg, version: str, *, sha: str = "") -> None:
        shutil.copy(pkg.path, source / pkg.path.name)
        (source / "latest.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "latest": {
                        "version": version,
                        "file": pkg.path.name,
                        "sha256": sha or sha256_file(source / pkg.path.name),
                    },
                }
            ),
            encoding="utf-8",
        )

    sync_docs = write_docs(work / "docs_sync", {"sync": "Etcher-A"})
    s1 = build(sync_docs, out, keys / "private.pem", "2026.12.4")
    publish(s1, "2026.12.4")
    r1 = await sync_package_async(str(source), settings=settings, activate=True)
    r2 = await sync_package_async(str(source), settings=settings, activate=True)
    record(
        "6 同步-新版本",
        "安装并激活",
        f"{r1['status']} → {r1.get('version')}",
        r1["status"] == "installed" and r1.get("version") == "2026.12.4",
    )
    record("7 同步-同版本", "跳过不重装", r2["status"], r2["status"] == "up_to_date")

    s2 = build(sync_docs, out, keys / "private.pem", "2026.12.5")
    publish(s2, "2026.12.5", sha="0" * 64)
    try:
        await sync_package_async(str(source), settings=settings, activate=True)
        record("8 同步-哈希不符", "SYNC_HASH_MISMATCH", "未抛错", False)
    except PackageError as exc:
        record("8 同步-哈希不符", "SYNC_HASH_MISMATCH", exc.code, exc.code == "SYNC_HASH_MISMATCH")

    # ---- 9. 可复现回归 ----
    a = build(multi, out, keys / "private.pem", "2026.12.6")
    b = build(multi, out, keys / "private.pem", "2026.12.6")
    ha = hashlib.sha256(a.path.read_bytes()).hexdigest()
    hb = hashlib.sha256(b.path.read_bytes()).hexdigest()
    record("9 可复现回归", "两次构建哈希一致", f"{ha[:12]}… / {hb[:12]}…", ha == hb)


def print_report() -> int:
    if not ROWS:
        print("没有任何验收项产生结果（脚本在第一步就失败了）")
        return 1
    width = max(len(row.name) for row in ROWS) + 2
    print()
    print("=" * 92)
    print(f"{'验收项'.ljust(width)} {'期望'.ljust(34)} {'实际'.ljust(34)} 结论")
    print("-" * 92)
    for row in ROWS:
        print(
            f"{row.name.ljust(width)} {row.expected[:32].ljust(34)} "
            f"{row.actual[:32].ljust(34)} {'PASS' if row.ok else 'FAIL'}"
        )
    print("=" * 92)
    failed = [row for row in ROWS if not row.ok]
    print(f"合计 {len(ROWS)} 项，通过 {len(ROWS) - len(failed)} 项，失败 {len(failed)} 项")
    if failed:
        print("失败项：" + "、".join(row.name for row in failed))
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M2 验收")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="m2-acceptance-"))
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
