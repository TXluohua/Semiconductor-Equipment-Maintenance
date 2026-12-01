#!/usr/bin/env python
"""创建账号 / 查看账号（最小登录）。

用法
    .venv/bin/python scripts/create_user.py --list
    .venv/bin/python scripts/create_user.py --username alice --role engineer
    .venv/bin/python scripts/create_user.py --username admin --role admin --password 'S3cret!'

不传 --password 时交互输入（不回显）。
角色：admin（全部写权限）/ engineer（默认，全部只读 + 问答）/
      operator（维护 + 安全）/ guest（只看安全标准）。
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

from backend.security.users import ROLES, create_user, list_users  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="创建/查看账号")
    parser.add_argument("--list", action="store_true", help="列出账号")
    parser.add_argument("--username", help="用户名")
    parser.add_argument("--role", default="engineer", choices=ROLES, help="角色")
    parser.add_argument("--password", help="密码（不传则交互输入）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.list or not args.username:
        users = asyncio.run(list_users())
        if not users:
            print("还没有账号：用 --username 创建一个（首次部署也可以设 BOOTSTRAP_ADMIN_PASSWORD）")
            return 0
        print(f"共 {len(users)} 个账号：")
        for item in users:
            state = "启用" if item["enabled"] else "停用"
            print(f"  - {item['username']:<16} {item['role']:<10} {state}  {item['created_at']}")
        return 0

    password = args.password or getpass.getpass("密码（至少 6 位）：")
    try:
        result = asyncio.run(create_user(args.username, password, role=args.role))
    except ValueError as exc:
        print(f"创建失败：{exc}")
        return 1
    print(f"已创建 {result['username']}（{result['role']}），user_id={result['user_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
