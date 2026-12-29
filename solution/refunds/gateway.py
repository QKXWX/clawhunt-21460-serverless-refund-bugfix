"""Batch gateway: per-record isolation, idempotency, and response mapping."""

from __future__ import annotations

from typing import Any

from .state_machine import plan_operation
from .storage import RefundStorage
from .validation import parse_body


def _message_id(record: Any) -> str | None:
    if isinstance(record, dict):
        value = record.get("messageId")
        if isinstance(value, str) and value.strip():
            return value
    return None


def process_batch(records: list[Any], store: Any) -> dict[str, Any]:
    """Process records in order and map the outcome to the public response."""

    adapter = RefundStorage(store)
    processed = 0
    duplicates = 0
    failed = 0
    failures: list[dict[str, str]] = []
    failed_message_ids: set[str] = set()
    touched_refunds: list[str] = []
    touched_refund_ids: set[str] = set()
    touched_orders: list[str] = []
    touched_order_ids: set[str] = set()

    def mark_failed(message_id: str | None) -> None:
        nonlocal failed
        failed += 1
        if message_id is not None and message_id not in failed_message_ids:
            failed_message_ids.add(message_id)
            failures.append({"itemIdentifier": message_id})

    def touch(order_id: str, refund_id: str) -> None:
        if refund_id not in touched_refund_ids:
            touched_refund_ids.add(refund_id)
            touched_refunds.append(refund_id)
        if order_id not in touched_order_ids:
            touched_order_ids.add(order_id)
            touched_orders.append(order_id)

    for record in records:
        message_id = _message_id(record)
        if not isinstance(record, dict) or message_id is None:
            mark_failed(message_id)
            continue

        try:
            event = parse_body(record.get("body"))
        except Exception:
            mark_failed(message_id)
            continue

        # Format validation comes first.  For well-formed records, a known
        # event_id is a duplicate even if its payload or business state changed.
        try:
            already_claimed = adapter.is_event_claimed(event.event_id)
        except Exception:
            mark_failed(message_id)
            continue
        if already_claimed:
            duplicates += 1
            touch(event.order_id, event.refund_id)
            continue

        # Business validation must finish before the idempotency key is claimed.
        try:
            order = adapter.get_order(event.order_id)
            refund = adapter.get_refund(event.refund_id)
            plan = plan_operation(event, order, refund)
        except Exception:
            mark_failed(message_id)
            continue

        try:
            claimed = adapter.claim_event(event.event_id)
        except Exception:
            mark_failed(message_id)
            continue
        if not claimed:
            duplicates += 1
            touch(event.order_id, event.refund_id)
            continue

        try:
            adapter.apply_plan(plan)
        except Exception:
            try:
                adapter.release_event(event.event_id)
            except Exception:
                pass
            mark_failed(message_id)
            continue

        processed += 1
        touch(event.order_id, event.refund_id)

    refunds: dict[str, dict[str, Any]] = {}
    for refund_id in touched_refunds:
        try:
            snapshot = adapter.get_refund(refund_id)
        except Exception:
            snapshot = None
        if snapshot is not None:
            refunds[refund_id] = snapshot

    orders: dict[str, dict[str, Any]] = {}
    for order_id in touched_orders:
        try:
            snapshot = adapter.get_order(order_id)
        except Exception:
            snapshot = None
        if snapshot is not None:
            orders[order_id] = snapshot

    return {
        "processed": processed,
        "duplicates": duplicates,
        "failed": failed,
        "refunds": refunds,
        "orders": orders,
        "batchItemFailures": failures,
    }
