"""Legacy refund-event handler.

This implementation was written for an early launch.  It handles the happy
path but has no idempotency ledger, no refund state machine, no cumulative
refund limit, and no per-record failure isolation.  The public entry point and
response shape must be preserved while fixing those defects.
"""

from __future__ import annotations

import json
from typing import Any

from .store import get_default_store


def _resolve_store(context: object | None) -> Any:
    store = getattr(context, "store", None)
    return store if store is not None else get_default_store()


def handler(event: dict, context: object | None = None) -> dict:
    records = event.get("Records", [])
    store = _resolve_store(context)
    processed = 0
    touched_refunds: list[str] = []
    touched_orders: list[str] = []

    for record in records:
        body = json.loads(record["body"])
        _event_id = body["event_id"]
        refund_id = body["refund_id"]
        order_id = body["order_id"]
        amount_cents = body["amount_cents"]
        currency = body["currency"]
        action = body["action"]

        order = store.get_order(order_id)
        refund = store.get_refund(refund_id)

        if action == "create":
            store.put_refund(
                {
                    "refund_id": refund_id,
                    "order_id": order_id,
                    "amount_cents": amount_cents,
                    "currency": currency,
                    "status": "pending",
                }
            )
            if order is not None:
                store.set_order_refunded(order_id, order["refunded_cents"] + amount_cents)
        elif action == "confirm":
            if refund is None:
                raise KeyError(refund_id)
            updated = dict(refund)
            updated["status"] = "confirmed"
            store.put_refund(updated)
        elif action == "cancel":
            if refund is None:
                raise KeyError(refund_id)
            updated = dict(refund)
            updated["status"] = "cancelled"
            store.put_refund(updated)
            if order is not None:
                store.set_order_refunded(order_id, order["refunded_cents"] - amount_cents)
        else:
            raise ValueError(f"unsupported action: {action}")

        processed += 1
        if refund_id not in touched_refunds:
            touched_refunds.append(refund_id)
        if order_id not in touched_orders:
            touched_orders.append(order_id)

    refunds: dict[str, dict] = {}
    for refund_id in touched_refunds:
        snapshot = store.get_refund(refund_id)
        if snapshot is not None:
            refunds[refund_id] = snapshot

    orders: dict[str, dict] = {}
    for order_id in touched_orders:
        snapshot = store.get_order(order_id)
        if snapshot is not None:
            orders[order_id] = snapshot

    return {
        "processed": processed,
        "duplicates": 0,
        "failed": 0,
        "refunds": refunds,
        "orders": orders,
        "batchItemFailures": [],
    }
