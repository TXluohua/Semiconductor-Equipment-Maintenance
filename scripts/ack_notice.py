#!/usr/bin/env python
"""确认「已知悉」安全通告。

用法
    .venv/bin/python scripts/ack_notice.py --operator alice
    .venv/bin/python scripts/ack_notice.py --operator alice --note "已转达班组并张贴"

适用场景：导入的安全类更新（severity=security）在客户侧需要管理员确认已知悉。
确认动作会写回 active.json 并留审计（谁、什么时候、对哪一版）。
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

from backend.packaging import PackageError, ack_notice, package_status  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="确认安全通告")
    parser.add_argument("--operator", default="", help="确认人（审计用）")
    parser.add_argument("--note", default="", help="确认备注")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    notice = (package_status().get("notice") or {})
    if not notice:
        print("当前没有激活的知识包，无需确认。")
        return 0
    if notice.get("severity") != "security":
        print("当前版本不是安全类更新，无需确认。")
        return 0
    if notice.get("acknowledged"):
        print(f"已确认过：{notice.get('acknowledged_by')} @ {notice.get('acknowledged_at')}")
        return 0

    print("安全通告：")
    print(notice.get("text") or "（无正文）")
    try:
        result = ack_notice(operator=args.operator, note=args.note)
    except PackageError as exc:
        print(f"确认失败[{exc.code}]：{exc.message}")
        return 1
    print(f"已确认 {result.get('version')}，确认人 {result.get('acknowledged_by')}")
    receipt = result.get("receipt") or {}
    if receipt:
        status = receipt.get("status")
        channel = receipt.get("channel")
        print(f"回执：{status}（{channel}）")
        if status == "queued":
            print("  已落 outbox；配置 RECEIPT_URL 后可用 scripts/flush_receipts.py 重试")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
