#!/usr/bin/env python
"""校验知识包（客户机到货第一件事）。

用法
    .venv/bin/python scripts/verify_package.py dist/packages/pkg-xxxx.zip
    .venv/bin/python scripts/verify_package.py pkg.zip --devices Etcher-A

退出码
    0 校验通过；1 校验失败（原因打印在 stderr 之前的 stdout）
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

from backend.packaging import PackageError, verify_package_file  # noqa: E402
from backend.setting import get_settings  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="校验知识包签名与完整性")
    parser.add_argument("package", help="知识包 zip 路径")
    parser.add_argument("--public-key", default=str(settings.package_public_key))
    parser.add_argument("--devices", default="", help="本机设备型号，逗号分隔")
    parser.add_argument(
        "--allow-unsigned", action="store_true", help="允许无签名包（仅联调用，不要上生产）"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    devices = [item.strip() for item in args.devices.split(",") if item.strip()]
    try:
        verified = verify_package_file(
            args.package,
            public_key=args.public_key,
            device_models=devices,
            require_signature=not args.allow_unsigned,
        )
    except PackageError as exc:
        print(f"校验失败[{exc.code}]：{exc.message}")
        return 1
    except FileNotFoundError as exc:
        print(f"校验失败：找不到文件 {exc.filename}")
        return 1

    manifest = verified.manifest
    print("校验通过")
    print(f"  包 ID      : {manifest.package_id}")
    print(f"  版本       : {manifest.version}")
    print(f"  文档数     : {manifest.document_count}")
    print(f"  适用设备   : {', '.join(manifest.applicable_devices) or '不限'}")
    print(f"  内容哈希   : {manifest.content_hash}")
    print(f"  签名       : {'已验证' if verified.signature_verified else '未签名（不推荐）'}")
    if verified.changelog:
        first = verified.changelog.strip().splitlines()[:3]
        print("  变更说明   : " + " / ".join(line.strip("# ") for line in first if line.strip()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
