#!/usr/bin/env python
"""回滚到历史版本（客户机执行）。

用法
    .venv/bin/python scripts/rollback.py --list
    .venv/bin/python scripts/rollback.py 2026.11.0
    .venv/bin/python scripts/rollback.py pkg-1a2b3c4d5e6f --operator alice

原理
----
回滚 = 目录切换（旧索引搬回自己的版本目录，目标版本的 index 搬到生效位置），
同盘 rename 是瞬时的。切换后立即做一次版本绑定自检，确认索引与包对得上。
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

from backend.packaging import (  # noqa: E402
    PackageError,
    installed_versions,
    package_status,
    rollback_to,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="回滚知识包版本")
    parser.add_argument("version", nargs="?", help="目标版本（版本号或包 ID）")
    parser.add_argument("--list", action="store_true", help="只列出已安装版本")
    parser.add_argument("--operator", default="", help="操作人（审计用）")
    parser.add_argument(
        "--scope-devices",
        default="",
        help="灰度批次：只在这些设备型号上激活，逗号分隔；留空表示全部",
    )
    parser.add_argument(
        "--scope-percentage",
        type=int,
        default=None,
        help="按比例灰度 0-100（按设备标识稳定哈希）；留空表示全部",
    )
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
            print(
                f"  - {item['version']:<12} {item['package_id']:<18} "
                f"{item['chunks']:>5} 切片  {item['installed_at']}"
            )
        return 0

    try:
        scope = [item.strip() for item in args.scope_devices.split(",") if item.strip()]
        result = rollback_to(
            args.version,
            operator=args.operator,
            scope_devices=scope,
            scope_percentage=args.scope_percentage,
        )
    except PackageError as exc:
        print(f"回滚失败[{exc.code}]：{exc.message}")
        return 1

    print("回滚完成")
    print(f"  当前版本 : {result['active_version']}（{result['active_package_id']}）")
    print(f"  切换前   : {result['previous_version'] or '（无）'}")
    print(f"  时间     : {result['activated_at']}")
    if result.get("scope"):
        print(f"  灰度批次 : {', '.join(result['scope'])}")
    if (result.get("scope_percentage") is not None):
        print(f"  灰度比例 : {result['scope_percentage']}%")
    status = package_status()
    binding = status.get("binding") or {}
    print(f"  绑定自检 : {'通过' if binding.get('ok') else binding.get('message')}")
    return 0 if binding.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
