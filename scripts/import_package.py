#!/usr/bin/env python
"""导入知识包（客户机执行）：校验 -> 建索引 -> 可选激活。

用法
    .venv/bin/python scripts/import_package.py dist/packages/pkg-xxxx.zip
    .venv/bin/python scripts/import_package.py pkg.zip --activate
    .venv/bin/python scripts/import_package.py pkg.zip --activate --operator alice
    .venv/bin/python scripts/import_package.py --status          # 看当前状态

注意
----
- 导入会**重建索引**（按包内文档），所以耗时随文档量增长；
- `--activate` 会切换当前生效索引。若服务正在运行并占用索引目录，
  Windows 上可能切换失败 —— 停服后重跑，或重启服务让启动流程完成激活。
"""

from __future__ import annotations

import argparse
import asyncio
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
    install_package,
    package_status,
    verify_binding,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="导入知识包")
    parser.add_argument("package", nargs="?", help="知识包 zip 路径")
    parser.add_argument("--activate", action="store_true", help="导入后立即生效")
    parser.add_argument("--replace", action="store_true", help="同包已存在时覆盖")
    parser.add_argument("--operator", default="", help="操作人（审计用）")
    parser.add_argument("--status", action="store_true", help="只查看当前状态，不导入")
    return parser


def _print_status() -> int:
    data = package_status()
    binding = data.get("binding") or {}
    print("当前状态")
    print(f"  严格模式 : {data.get('package_strict')}")
    print(f"  本机设备 : {', '.join(data.get('device_models') or []) or '未配置（不限）'}")
    if binding.get("managed") is False:
        print("  托管状态 : 未启用（没有 active.json，仍是手搓索引）")
    elif binding.get("ok"):
        active = binding.get("active") or {}
        print(f"  生效版本 : {active.get('version')}（{active.get('package_id')}）")
        print(f"  激活时间 : {active.get('activated_at')} 操作人 {active.get('operator')}")
        index = binding.get("index") or {}
        print(f"  索引     : {index.get('n_chunks')} 切片 / {index.get('provider')}")
    else:
        print(f"  绑定异常 : [{binding.get('error')}] {binding.get('message')}")
    versions = data.get("installed") or []
    print(f"  已安装   : {len(versions)} 个版本")
    for item in versions:
        flag = "已生效" if (binding.get("active") or {}).get("package_id") == item["package_id"] else ""
        print(
            f"    - {item['version']:<12} {item['package_id']:<18} "
            f"{item['chunks']:>5} 切片 {item['installed_at']} {flag}"
        )
    return 0 if binding.get("ok", True) else 1


async def _main_async(args: argparse.Namespace) -> int:
    try:
        result = await install_package(
            args.package,
            activate=args.activate,
            replace=args.replace,
            operator=args.operator,
        )
    except PackageError as exc:
        print(f"导入失败[{exc.code}]：{exc.message}")
        return 1
    except FileNotFoundError as exc:
        print(f"导入失败：找不到文件 {exc.filename}")
        return 1

    print("导入完成")
    print(f"  包 ID   : {result['package_id']}")
    print(f"  版本    : {result['version']}")
    print(f"  切片数  : {result['chunks']}")
    print(f"  签名    : {'已验证' if result['signature_verified'] else '未验证'}")
    print(f"  已激活  : {'是' if result['activated'] else '否（用 --activate 或 scripts/rollback.py 激活）'}")
    if result["activated"]:
        verify_binding()
    print()
    _print_status()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.status or not args.package:
        return _print_status()
    return asyncio.run(_main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
