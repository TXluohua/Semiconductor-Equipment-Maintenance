#!/usr/bin/env python
"""把一个文档目录打成签名的知识包（原厂打包机使用）。

用法
    .venv/bin/python scripts/pack.py --version 2026.11.1
    .venv/bin/python scripts/pack.py --docs data/raw --version 2026.11.1 \
        --devices Etcher-A,CVD-200 --out dist/packages --changelog CHANGELOG.md
    .venv/bin/python scripts/pack.py --version 2026.11.1 --private-key keys/private.pem

产物
----
    <out>/<package_id>.zip            可交付的包（manifest + 签名 + 文档）
    <out>/<package_id>.build.json     打包记录（不参与签名，仅排查用）

同一批文档 + 同一版本 + 同一私钥 -> 同一个 zip 哈希（可复现）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

from backend.packaging import PackageError, build_package  # noqa: E402
from backend.setting import get_settings  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="构建并签名知识包")
    parser.add_argument("--docs", default=str(ROOT / "data" / "raw"), help="文档目录")
    parser.add_argument("--out", default=str(ROOT / "dist" / "packages"), help="输出目录")
    parser.add_argument("--version", required=True, help="包版本，如 2026.11.1")
    parser.add_argument(
        "--private-key", default=str(settings.package_private_key), help="签名私钥路径"
    )
    parser.add_argument(
        "--devices", default="", help="适用设备型号，逗号分隔；留空表示不限"
    )
    parser.add_argument("--min-app-version", default="", help="要求的最低应用版本")
    parser.add_argument("--summary", default="", help="变更摘要（一行）")
    parser.add_argument(
        "--severity",
        default="normal",
        choices=["normal", "security"],
        help="变更级别；security 表示安全类更新，客户导入后必须确认「已知悉」",
    )
    parser.add_argument("--notice", default="", help="安全通告正文（severity=security 时必填）")
    parser.add_argument("--changelog", default="", help="变更说明文件（markdown）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = build_package(
            args.docs,
            args.out,
            version=args.version,
            private_key=args.private_key,
            applicable_devices=[item for item in args.devices.split(",") if item.strip()],
            min_app_version=args.min_app_version,
            summary=args.summary,
            changelog=args.changelog or None,
            severity=args.severity,
            notice=args.notice,
        )
    except PackageError as exc:
        print(f"失败[{exc.code}]：{exc.message}")
        return 1
    except FileNotFoundError as exc:
        print(f"失败：找不到文件 {exc.filename}（密钥是否已生成？先跑 scripts/gen_keys.py）")
        return 1

    manifest = result.manifest
    print("构建完成")
    print(f"  包 ID      : {manifest.package_id}")
    print(f"  版本       : {manifest.version}")
    print(f"  文档数     : {manifest.document_count}")
    print(f"  适用设备   : {', '.join(manifest.applicable_devices) or '不限'}")
    print(f"  变更级别   : {manifest.severity}")
    print(f"  内容哈希   : {manifest.content_hash}")
    print(f"  zip        : {result.path}")
    print(f"  zip sha256 : {result.zip_sha256}")
    print()
    print("交付前请把 zip 与 build.json 一起归档；build.json 不参与签名，仅供排查。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
