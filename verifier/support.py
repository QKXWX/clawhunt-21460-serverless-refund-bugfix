"""Shared helpers for the independent refund verifier.

The target package is selected by REFUNDS_TARGET_ROOT and imported fresh in
its own unittest process.  Nothing here imports modules from the reference
solution: the store, oracle and validation helpers below are an independent
implementation of the public contract in task.md.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TARGET_ROOT = Path(os.environ.get("REFUNDS_TARGET_ROOT", str(ROOT / "solution"))).resolve()

if not (TARGET_ROOT / "refunds").is_dir():
    raise RuntimeError(f"refunds package not found under {TARGET_ROOT}")

for _name in list(sys.modules):
    if _name == "refunds" or _name.startswith("refunds."):
        del sys.modules[_name]
sys.path.insert(0, str(TARGET_ROOT))
import refunds  # noqa: E402

handler = refunds.handler

_CURRENCY = re.compile(r"[A-Z]{3}")
_ACTIONS = frozenset({"create", "confirm", "cancel"})


def make_order(
    order_id: str,
    paid_cents: int,
    currency: str = "CNY",
    status: str = "paid",
    refunded_cents: int = 0,
) -> dict[str, Any]:
    return {
        "order_id": order_id,
        "paid_cents": paid_cents,
        "refunded_cents": refunded_cents,
        "currency": currency,
        "status": status,
    }


def valid_body(
    event_id: Any,
    refund_id: Any,
    order_id: Any,
    amount_cents: Any,
    currency: Any = "CNY",
    action: Any = "create",
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "event_id": event_id,
        "refund_id": refund_id,
        "order_id": order_id,
        "amount_cents": amount_cents,
        "currency": currency,
        "action": action,
    }
    body.update(extra)
    return body


def make_record(message_id: Any, body: Any) -> dict[str, Any]:
    record: dict[str, Any] = {}
    if message_id is not None:
        record["messageId"] = message_id
    record["body"] = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    return record


class VerifierStore:
    """Independent implementation of the documented persistence protocol."""

    def __init__(self) -> None:
        self._claimed: set[str] = set()
        self._orders: dict[str, dict[str, Any]] = {}
        self._refunds: dict[str, dict[str, Any]] = {}

    def seed_order(self, order: dict[str, Any]) -> None:
        snapshot = {
            "order_id": order["order_id"],
            "paid_cents": order["paid_cents"],
            "refunded_cents": order.get("refunded_cents", 0),
            "currency": order["currency"],
            "status": order["status"],
        }
        self._orders[snapshot["order_id"]] = snapshot

    def set_order_status(self, order_id: str, status: str) -> None:
        """Test-only helper for simulating an order changing after creation."""

        order = self._orders.get(order_id)
        if order is None:
            raise KeyError(order_id)
        order["status"] = status

    def is_event_claimed(self, event_id: str) -> bool:
        return event_id in self._claimed

    def claim_event(self, event_id: str) -> bool:
        if event_id in self._claimed:
            return False
        self._claimed.add(event_id)
        return True

    def release_event(self, event_id: str) -> None:
        self._claimed.discard(event_id)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        order = self._orders.get(order_id)
        return dict(order) if order is not None else None

    def get_refund(self, refund_id: str) -> dict[str, Any] | None:
        refund = self._refunds.get(refund_id)
        return dict(refund) if refund is not None else None

    def put_refund(self, refund: dict[str, Any]) -> None:
        self._refunds[refund["refund_id"]] = dict(refund)

    def delete_refund(self, refund_id: str) -> None:
        self._refunds.pop(refund_id, None)

    def set_order_refunded(self, order_id: str, refunded_cents: int) -> None:
        order = self._orders.get(order_id)
        if order is None:
            raise KeyError(order_id)
        order["refunded_cents"] = refunded_cents

    def claimed_event_ids(self) -> set[str]:
        return set(self._claimed)

    def order_ids(self) -> set[str]:
        return set(self._orders)

    def refund_ids(self) -> set[str]:
        return set(self._refunds)


def _message_id(record: Any) -> str | None:
    if isinstance(record, dict):
        value = record.get("messageId")
        if isinstance(value, str) and value.strip():
            return value
    return None


def _parse_event(body: Any) -> dict[str, Any] | None:
    if not isinstance(body, str):
        return None
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None

    event: dict[str, Any] = {}
    for field in ("event_id", "refund_id", "order_id"):
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            return None
        event[field] = value.strip()

    action = payload.get("action")
    if not isinstance(action, str) or action not in _ACTIONS:
        return None
    event["action"] = action

    amount = payload.get("amount_cents")
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        return None
    event["amount_cents"] = amount

    currency = payload.get("currency")
    if not isinstance(currency, str) or _CURRENCY.fullmatch(currency) is None:
        return None
    event["currency"] = currency
    return event


def _matching_pending_refund(refund: Any, event: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(refund, dict):
        return None
    if (
        refund.get("order_id") != event["order_id"]
        or refund.get("amount_cents") != event["amount_cents"]
        or refund.get("currency") != event["currency"]
        or refund.get("status") != "pending"
    ):
        return None
    return refund


def _plan_for_oracle(
    event: dict[str, Any],
    order: dict[str, Any] | None,
    refund: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any] | None, int, int] | None:
    """Return (new_refund, previous_refund, old_total, new_total) or None."""

    action = event["action"]
    if action == "create":
        if not isinstance(order, dict):
            return None
        if order.get("status") != "paid" or order.get("currency") != event["currency"]:
            return None
        if refund is not None:
            return None
        paid = order.get("paid_cents")
        old_total = order.get("refunded_cents")
        if isinstance(paid, bool) or not isinstance(paid, int) or paid <= 0:
            return None
        if isinstance(old_total, bool) or not isinstance(old_total, int) or old_total < 0:
            return None
        if event["amount_cents"] > paid - old_total:
            return None
        new_refund = {
            "refund_id": event["refund_id"],
            "order_id": event["order_id"],
            "amount_cents": event["amount_cents"],
            "currency": event["currency"],
            "status": "pending",
        }
        return new_refund, None, old_total, old_total + event["amount_cents"]

    if action == "confirm":
        if not isinstance(order, dict):
            return None
        if order.get("status") != "paid" or order.get("currency") != event["currency"]:
            return None
        pending = _matching_pending_refund(refund, event)
        if pending is None:
            return None
        old_total = order.get("refunded_cents")
        if isinstance(old_total, bool) or not isinstance(old_total, int) or old_total < 0:
            return None
        updated = dict(pending)
        updated["status"] = "confirmed"
        return updated, dict(pending), old_total, old_total

    if action == "cancel":
        if not isinstance(order, dict):
            return None
        pending = _matching_pending_refund(refund, event)
        if pending is None:
            return None
        old_total = order.get("refunded_cents")
        if isinstance(old_total, bool) or not isinstance(old_total, int) or old_total < 0:
            return None
        if old_total < event["amount_cents"]:
            return None
        updated = dict(pending)
        updated["status"] = "cancelled"
        return updated, dict(pending), old_total, old_total - event["amount_cents"]

    return None


def oracle_batch(records: list[Any], store: VerifierStore) -> dict[str, Any]:
    """Compute the contract's expected result independently of the target."""

    processed = duplicates = failed = 0
    failures: list[dict[str, str]] = []
    failed_ids: set[str] = set()
    refund_order: list[str] = []
    refund_seen: set[str] = set()
    order_order: list[str] = []
    order_seen: set[str] = set()

    def fail(message_id: str | None) -> None:
        nonlocal failed
        failed += 1
        if message_id is not None and message_id not in failed_ids:
            failed_ids.add(message_id)
            failures.append({"itemIdentifier": message_id})

    def touch(order_id: str, refund_id: str) -> None:
        if refund_id not in refund_seen:
            refund_seen.add(refund_id)
            refund_order.append(refund_id)
        if order_id not in order_seen:
            order_seen.add(order_id)
            order_order.append(order_id)

    for record in records:
        message_id = _message_id(record)
        if not isinstance(record, dict) or message_id is None:
            fail(message_id)
            continue

        event = _parse_event(record.get("body"))
        if event is None:
            fail(message_id)
            continue

        try:
            already = store.is_event_claimed(event["event_id"])
        except Exception:
            fail(message_id)
            continue
        if already:
            duplicates += 1
            touch(event["order_id"], event["refund_id"])
            continue

        try:
            order = store.get_order(event["order_id"])
            refund = store.get_refund(event["refund_id"])
        except Exception:
            fail(message_id)
            continue
        plan = _plan_for_oracle(event, order, refund)
        if plan is None:
            fail(message_id)
            continue

        try:
            claimed = store.claim_event(event["event_id"])
        except Exception:
            fail(message_id)
            continue
        if not claimed:
            duplicates += 1
            touch(event["order_id"], event["refund_id"])
            continue

        new_refund, previous_refund, old_total, new_total = plan
        action = event["action"]
        try:
            if action == "create":
                store.set_order_refunded(event["order_id"], new_total)
                store.put_refund(new_refund)
            elif action == "confirm":
                store.put_refund(new_refund)
            else:
                store.put_refund(new_refund)
                store.set_order_refunded(event["order_id"], new_total)
        except Exception:
            # Best-effort compensation mirroring the public retry contract.
            try:
                if action == "create":
                    store.delete_refund(event["refund_id"])
                    store.set_order_refunded(event["order_id"], old_total)
                else:
                    if previous_refund is not None:
                        store.put_refund(previous_refund)
                    if action == "cancel":
                        store.set_order_refunded(event["order_id"], old_total)
                store.release_event(event["event_id"])
            except Exception:
                pass
            fail(message_id)
            continue

        processed += 1
        touch(event["order_id"], event["refund_id"])

    refunds: dict[str, dict[str, Any]] = {}
    for refund_id in refund_order:
        try:
            snapshot = store.get_refund(refund_id)
        except Exception:
            snapshot = None
        if snapshot is not None:
            refunds[refund_id] = snapshot

    orders: dict[str, dict[str, Any]] = {}
    for order_id in order_order:
        try:
            snapshot = store.get_order(order_id)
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
