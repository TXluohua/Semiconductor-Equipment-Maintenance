#!/usr/bin/env python
"""重试投递通告回执（outbox）。

用法
    .venv/bin/python scripts/flush_receipts.py
    .venv/bin/python scripts/flush_receipts.py --status

前提：`.env` 里配置了 `RECEIPT_URL`（原厂回执接收地址）。
没配地址时回执只留在本地 outbox，本脚本不会把它们发出去。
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

from backend.packaging import flush_receipts, outbox_status  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="重试投递回执")
    parser.add_argument("--status", action="store_true", help="只看队列状态")
    parser.add_argument("--limit", type=int, default=50, help="本次最多尝试多少条")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    status = outbox_status()
    print(f"通道：{status['channel']}  待发：{status['pending']}  已发：{status['sent']}")
    if status.get("receipt_url"):
        print(f"回执地址：{status['receipt_url']}")
    if args.status:
        for item in status["items"]:
            print(f"  - {item.get('version')} {item.get('receipt_id')} {item.get('queued_at')}")
        return 0
    result = flush_receipts(limit=args.limit)
    print(f"重试完成：发送 {result['sent']}，失败 {result['failed']}，剩余 {result['remaining']}")
    return 0 if result.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
