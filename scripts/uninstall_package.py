#!/usr/bin/env python
"""卸载一个非生效的知识包版本。

用法
    .venv/bin/python scripts/uninstall_package.py --list
    .venv/bin/python scripts/uninstall_package.py 2026.11.0 --operator alice

约束
    - 不能卸载当前生效版本（先 rollback 到其它版本）；
    - 不能卸载有待重启生效切换的版本（先重启完成或处理 pending）。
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

from backend.packaging import PackageError, installed_versions, uninstall_version  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="卸载非生效版本")
    parser.add_argument("version", nargs="?", help="包 ID 或版本号")
    parser.add_argument("--list", action="store_true", help="只列出已安装版本")
    parser.add_argument("--operator", default="", help="操作人（审计用）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.list or not args.version:
        versions = installed_versions()
        if not versions:
            print("还没有安装任何知识包")
            return 0
        print(f"已安装 {len(versions)} 个版本：")
        for item in versions:
            flag = " ← 生效中" if item.get("active") else ""
            print(
                f"  - {item['version']:<12} {item['package_id']:<18} "
                f"{item['chunks']:>5} 切片  {item['installed_at']}{flag}"
            )
        return 0

    try:
        result = uninstall_version(args.version, operator=args.operator)
    except PackageError as exc:
        print(f"卸载失败[{exc.code}]：{exc.message}")
        return 1
    print(f"已卸载 {result['version']}（{result['package_id']}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
