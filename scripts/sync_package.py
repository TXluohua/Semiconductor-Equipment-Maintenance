#!/usr/bin/env python
"""从发布源同步知识包（在线增量 / 离线源均可）。

用法
    # 源是目录（U 盘 / 内网共享）
    .venv/bin/python scripts/sync_package.py --source D:/release/smka

    # 源是 HTTP 站点
    .venv/bin/python scripts/sync_package.py --source https://pkg.example.com/smka

    # 只看有没有新版本，不安装
    .venv/bin/python scripts/sync_package.py --source ... --check

    # 强制重装当前版本（现场修复用）
    .venv/bin/python scripts/sync_package.py --source ... --force

发布源只需要一个 `latest.json`：

    {"schema_version": "1.0",
     "latest": {"version": "2026.12.1", "file": "pkg-xxxx.zip", "sha256": "…", "notes": "…"}}

行为：版本不新则跳过；下载后先比 sha256，再走签名/文件哈希校验，两道都过才安装。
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

from backend.packaging import PackageError, fetch_index, package_status, sync_package  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="从发布源同步知识包")
    parser.add_argument("--source", required=True, help="发布源目录或 HTTP 基地址")
    parser.add_argument("--activate", action="store_true", default=True, help="安装后立即激活（默认开）")
    parser.add_argument("--no-activate", dest="activate", action="store_false")
    parser.add_argument("--force", action="store_true", help="版本不比当前新也重装")
    parser.add_argument("--check", action="store_true", help="只检查，不下载安装")
    parser.add_argument("--operator", default="", help="操作人（审计用）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        latest = fetch_index(args.source)
        status = package_status()
        current = ((status.get("binding") or {}).get("active") or {}).get("version") or "（未激活）"
        print(f"发布源最新版本：{latest['version']}（{latest['file']}）")
        print(f"本机当前版本  ：{current}")
        if args.check:
            return 0
        result = sync_package(
            args.source,
            activate=args.activate,
            force=args.force,
            operator=args.operator,
        )
    except PackageError as exc:
        print(f"同步失败[{exc.code}]：{exc.message}")
        return 1
    except OSError as exc:
        print(f"同步失败：无法访问发布源（{exc}）")
        return 1

    if result["status"] == "up_to_date":
        print("已是最新版本，跳过。")
        return 0

    print("同步完成")
    print(f"  版本   : {result['previous_version'] or '（无）'} → {result['version']}")
    print(f"  包 ID  : {result['package_id']}")
    print(f"  切片数 : {result['chunks']}")
    print(f"  已激活 : {'是' if result['activated'] else '否'}")
    if result.get("notes"):
        print(f"  说明   : {result['notes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
