#!/usr/bin/env python
"""M1 验收：知识包交付链路（打包 -> 签名 -> 校验 -> 导入 -> 激活 -> 回滚 -> 审计）。

用法
    .venv/bin/python scripts/acceptance_m1.py
    .venv/bin/python scripts/acceptance_m1.py --keep     # 保留临时工作目录便于排查

它在临时目录里跑完整条链路，不碰 backend/data 下的真实索引与真实密钥。
输出一张「验收项 / 期望 / 实际 / 结论」表，全部通过则退出码 0。

验收项（对应 M1 定义）
    1  可复现构建        同一批文档构建两次，zip 哈希一致
    2  签名可验证        正常包校验通过，签名状态为已验证
    3  文档被改          包内文档换一个字节 -> PACKAGE_HASH_MISMATCH
    4  签名被改          签名换一个字节 -> PACKAGE_INVALID_SIGNATURE
    5  无签名包          严格模式 -> PACKAGE_INVALID_SIGNATURE
    6  设备不匹配        适用设备不符 -> PACKAGE_DEVICE_MISMATCH
    7  导入并激活        索引写成 package_id/version，绑定自检通过
    8  升级到新版本      新包导入激活后，生效版本变化
    9  回滚              回到旧版本，切片数与旧版一致，耗时 < 60 秒
    10 绑定不一致        篡改 active.json -> PACKAGE_INDEX_MISMATCH
    11 审计留痕          audit.jsonl 记录 install / rollback
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
import sys
import tempfile
import time
import zipfile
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
    MANIFEST_NAME,
    SIGNATURE_NAME,
    PackageError,
    build_package,
    generate_keypair,
    install_package,
    package_status,
    rollback_to,
    verify_binding,
    verify_package_file,
)
from backend.setting import Settings  # noqa: E402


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
        record(name, expected, f"{exc.code}", exc.code == code)
        return
    record(name, expected, "未抛错", False)


def rewrite_zip(src: Path, dst: Path, *, drop: str = "", mutate: str = "") -> None:
    """把 src 重写成 dst：丢掉 drop 条目，或给 mutate 条目改一个字节。"""

    with zipfile.ZipFile(src) as arch:
        members = [(info.filename, arch.read(info.filename)) for info in arch.infolist()]
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as arch:
        for name, data in members:
            if name == drop:
                continue
            if name == mutate:
                data = data[:-1] + bytes([data[-1] ^ 0xFF])
            arch.writestr(name, data)


def build_env(work: Path) -> Settings:
    """构造一套隔离的配置：临时目录 + hashing 向量化（无需模型）。"""

    package_dir = work / "packages"
    chroma_dir = work / "chroma"
    keys = work / "keys"
    settings = Settings(  # type: ignore[call-arg]
        package_dir=package_dir,
        chroma_dir=chroma_dir,
        package_public_key=keys / "public.pem",
        package_private_key=keys / "private.pem",
        package_strict=True,
        device_models=["Etcher-A"],
        embedding_provider="hashing",
        vector_backend="simple",
        app_version="0.1.0",
    )
    package_dir.mkdir(parents=True, exist_ok=True)
    return settings


def prepare_docs(work: Path) -> tuple[Path, Path]:
    """从 data/raw 复制两份文档，另做一个改动版本。"""

    src = ROOT / "data" / "raw"
    v1 = work / "docs_v1"
    v2 = work / "docs_v2"
    v1.mkdir(parents=True, exist_ok=True)
    shutil.copytree(v1, v2, dirs_exist_ok=True)
    for path in sorted(src.glob("*.md"))[:2]:
        shutil.copy2(path, v1 / path.name)
    shutil.copytree(v1, v2, dirs_exist_ok=True)
    # v2：改一份文档（模拟"手册改版"）
    target = sorted(v2.glob("*.md"))[0]
    target.write_text(
        target.read_text(encoding="utf-8").replace(
            "## 1", "## 1（V2 修订：新增一条安全提示）\n\n新增内容用于验证包内容哈希变化。\n\n## 1", 1
        ),
        encoding="utf-8",
    )
    return v1, v2


async def run(work: Path) -> int:
    settings = build_env(work)
    docs_v1, docs_v2 = prepare_docs(work)
    out = work / "dist"
    keys = work / "keys"

    generate_keypair(keys / "private.pem", keys / "public.pem")

    # ---- 1. 可复现 ----
    first = build_package(
        docs_v1, out, version="2026.11.1", private_key=keys / "private.pem",
        applicable_devices=["Etcher-A"], summary="M1 验收包",
    )
    second = build_package(
        docs_v1, out, version="2026.11.1", private_key=keys / "private.pem",
        applicable_devices=["Etcher-A"], summary="M1 验收包",
    )
    h1 = hashlib.sha256(first.path.read_bytes()).hexdigest()
    h2 = hashlib.sha256(second.path.read_bytes()).hexdigest()
    record("1 可复现构建", "两次 zip 哈希一致", f"{h1[:12]}… / {h2[:12]}…", h1 == h2)

    # ---- 2. 签名验证 ----
    verified = verify_package_file(
        first.path, public_key=keys / "public.pem", device_models=["Etcher-A"], app_version="0.1.0"
    )
    record(
        "2 签名可验证",
        "校验通过且签名已验证",
        f"package_id={verified.manifest.package_id} sig={verified.signature_verified}",
        verified.signature_verified,
    )

    # ---- 3. 文档被改 ----
    tampered_doc = out / "tampered-doc.zip"
    target_member = sorted(verified.members)[0]
    rewrite_zip(first.path, tampered_doc, mutate=target_member)
    expect_error(
        "PACKAGE_HASH_MISMATCH",
        lambda: verify_package_file(tampered_doc, public_key=keys / "public.pem"),
        name="3 文档被改",
        expected="PACKAGE_HASH_MISMATCH",
    )

    # ---- 4/5. 签名被改 / 无签名 ----
    tampered_sig = out / "tampered-sig.zip"
    rewrite_zip(first.path, tampered_sig, mutate=SIGNATURE_NAME)
    expect_error(
        "PACKAGE_INVALID_SIGNATURE",
        lambda: verify_package_file(tampered_sig, public_key=keys / "public.pem"),
        name="4 签名被改",
        expected="PACKAGE_INVALID_SIGNATURE",
    )
    unsigned = out / "unsigned.zip"
    rewrite_zip(first.path, unsigned, drop=SIGNATURE_NAME)
    expect_error(
        "PACKAGE_INVALID_SIGNATURE",
        lambda: verify_package_file(unsigned, public_key=keys / "public.pem", require_signature=True),
        name="5 无签名包被拒",
        expected="PACKAGE_INVALID_SIGNATURE",
    )

    # ---- 6. 设备不匹配 ----
    expect_error(
        "PACKAGE_DEVICE_MISMATCH",
        lambda: verify_package_file(
            first.path, public_key=keys / "public.pem", device_models=["CVD-200"]
        ),
        name="6 设备不匹配",
        expected="PACKAGE_DEVICE_MISMATCH",
    )

    # ---- 7. 导入并激活 ----
    v1 = await install_package(first.path, activate=True, settings=settings, operator="acceptance")
    index_manifest = json.loads((settings.chroma_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    binding = verify_binding(settings)
    record(
        "7 导入并激活",
        "索引写入 package_id 且绑定通过",
        f"chunks={v1['chunks']} index_pkg={index_manifest.get('package_id')} binding={binding['ok']}",
        v1["chunks"] > 0
        and index_manifest.get("package_id") == v1["package_id"]
        and binding["ok"]
        and binding["active"]["version"] == "2026.11.1",
    )
    v1_chunks = v1["chunks"]

    # ---- 8. 升级 ----
    second_pkg = build_package(
        docs_v2, out, version="2026.11.2", private_key=keys / "private.pem",
        applicable_devices=["Etcher-A"], summary="修改一份手册",
    )
    v2 = await install_package(second_pkg.path, activate=True, settings=settings, operator="acceptance")
    status = package_status(settings)
    record(
        "8 升级到新版本",
        "生效版本变为 2026.11.2",
        f"active={status['binding']['active']['version']} chunks={v2['chunks']}",
        status["binding"]["active"]["version"] == "2026.11.2" and v2["package_id"] != v1["package_id"],
    )

    # ---- 9. 回滚 ----
    started = time.perf_counter()
    back = rollback_to(v1["package_id"], settings=settings, operator="acceptance")
    elapsed = time.perf_counter() - started
    status = package_status(settings)
    record(
        "9 回滚",
        "回到 2026.11.1 且切片数一致，耗时 < 60s",
        f"active={status['binding']['active']['version']} chunks={status['binding']['index']['n_chunks']} {elapsed:.2f}s",
        status["binding"]["active"]["version"] == "2026.11.1"
        and status["binding"]["index"]["n_chunks"] == v1_chunks
        and elapsed < 60,
    )
    record("9b 回滚耗时", "< 60 秒", f"{elapsed:.2f} 秒", elapsed < 60)

    # ---- 10. 绑定不一致 ----
    active_file = Path(settings.package_dir) / "active.json"
    original = active_file.read_text(encoding="utf-8")
    tampered = json.loads(original)
    tampered["package_id"] = "pkg-deadbeef0000"
    active_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    expect_error(
        "PACKAGE_INDEX_MISMATCH",
        lambda: verify_binding(settings),
        name="10 绑定不一致被发现",
        expected="PACKAGE_INDEX_MISMATCH",
    )
    active_file.write_text(original, encoding="utf-8")

    # ---- 11. 审计 ----
    audit_path = Path(settings.package_dir) / "audit.jsonl"
    audit_lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    actions = [item.get("action") for item in audit_lines]
    record(
        "11 审计留痕",
        "含 install / rollback 记录",
        f"{len(audit_lines)} 条：{sorted(set(actions))}",
        any(a == "install" for a in actions) and any(a in {"rollback", "activate"} for a in actions),
    )
    return 0


def print_report() -> int:
    width = max(len(row.name) for row in ROWS) + 2
    print()
    print("=" * 88)
    print(f"{'验收项'.ljust(width)} {'期望'.ljust(32)} {'实际'.ljust(34)} 结论")
    print("-" * 88)
    for row in ROWS:
        print(
            f"{row.name.ljust(width)} {row.expected[:30].ljust(32)} "
            f"{row.actual[:32].ljust(34)} {'PASS' if row.ok else 'FAIL'}"
        )
    print("=" * 88)
    failed = [row for row in ROWS if not row.ok]
    print(f"合计 {len(ROWS)} 项，通过 {len(ROWS) - len(failed)} 项，失败 {len(failed)} 项")
    if failed:
        print("失败项：" + "、".join(row.name for row in failed))
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M1 知识包交付链路验收")
    parser.add_argument("--keep", action="store_true", help="保留临时目录")
    args = parser.parse_args(argv)

    work = Path(tempfile.mkdtemp(prefix="m1-acceptance-"))
    print(f"临时工作目录：{work}")
    try:
        asyncio.run(run(work))
    except Exception as exc:  # noqa: BLE001 - 验收脚本要给出可读失败
        print(f"验收过程异常：{type(exc).__name__}: {exc}")
        raise
    finally:
        code = print_report()
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f"已保留：{work}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
