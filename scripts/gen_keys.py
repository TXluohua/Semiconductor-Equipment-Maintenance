#!/usr/bin/env python
"""生成知识包签名密钥（只在打包机上执行一次）。

用法
    .venv/bin/python scripts/gen_keys.py                      # 默认写到 backend/config/
    .venv/bin/python scripts/gen_keys.py --private keys/private.pem --public keys/public.pem
    .venv/bin/python scripts/gen_keys.py --overwrite          # 强制覆盖

约定
----
- **私钥只留在打包机**，不要拷到客户机、不要进版本库；
- 客户机只需要 `package_public.pem`；
- 换密钥会让所有旧包验签失败，相当于换发版身份，慎做。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:  # Windows 控制台默认不是 UTF-8
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

from backend.packaging import PackageError, generate_keypair  # noqa: E402
from backend.setting import get_settings  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="生成 Ed25519 签名密钥")
    parser.add_argument("--private", default=str(settings.package_private_key))
    parser.add_argument("--public", default=str(settings.package_public_key))
    parser.add_argument("--overwrite", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        private_path, public_path = generate_keypair(
            args.private, args.public, overwrite=args.overwrite
        )
    except PackageError as exc:
        print(f"失败：{exc.message}")
        return 1

    print("密钥已生成：")
    print(f"  私钥（只留打包机）：{private_path}")
    print(f"  公钥（可分发客户机）：{public_path}")
    print()
    print("提醒：私钥不要进版本库；客户机只放公钥。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
