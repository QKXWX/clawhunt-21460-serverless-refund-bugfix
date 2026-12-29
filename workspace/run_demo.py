"""Run a synthetic refund batch against the workspace implementation."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

from refunds import MemoryStore, handler

DEMO_ORDER = {
    "order_id": "demo-order-1",
    "paid_cents": 5000,
    "refunded_cents": 0,
    "currency": "CNY",
    "status": "paid",
}


def main() -> None:
    if len(sys.argv) > 1:
        batch_path = Path(sys.argv[1]).resolve()
    else:
        batch_path = Path(__file__).parent / "examples" / "refund_events_batch.json"
    batch = json.loads(batch_path.read_text(encoding="utf-8"))

    store = MemoryStore()
    store.seed_order(dict(DEMO_ORDER))
    result = handler(batch, SimpleNamespace(store=store))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
