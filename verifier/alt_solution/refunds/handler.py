"""A structurally different correct implementation used by the verifier.

Everything (default store, validation, state rules, batch processing and
compensation) lives in this one module.  It deliberately does not reuse the
reference solution's module layout, but it must satisfy the same public
behaviour described in task.md.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from threading import Lock
from typing import Any

_CURRENCY = re.compile(r"[A-Z]{3}")
_ACTIONS = frozenset({"create", "confirm", "cancel"})
_ORDER_STATUSES = frozenset({"paid", "closed", "unpaid"})


class _BadInput(ValueError):
    """A record or body violates the input contract."""


class _RuleBroken(ValueError):
    """A well-formed event violates a business rule."""


@dataclass(frozen=True, slots=True)
class _Event:
    event_id: str
    refund_id: str
    order_id: str
    amount_cents: int
    currency: str
    action: str


class MemoryStore:
    """Local default store; the verifier normally injects its own store."""

    def __init__(self) -> None:
        self._claimed: set[str] = set()
        self._orders: dict[str, dict[str, Any]] = {}
        self._refunds: dict[str, dict[str, Any]] = {}
        self._lock = Lock()

    def is_event_claimed(self, event_id: str) -> bool:
        with self._lock:
            return event_id in self._claimed

    def claim_event(self, event_id: str) -> bool:
        with self._lock:
            if event_id in self._claimed:
                return False
            self._claimed.add(event_id)
            return True

    def release_event(self, event_id: str) -> None:
        with self._lock:
            self._claimed.discard(event_id)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        with self._lock:
            order = self._orders.get(order_id)
            return dict(order) if order is not None else None

    def get_refund(self, refund_id: str) -> dict[str, Any] | None:
        with self._lock:
            refund = self._refunds.get(refund_id)
            return dict(refund) if refund is not None else None

    def put_refund(self, refund: dict[str, Any]) -> None:
        with self._lock:
            self._refunds[refund["refund_id"]] = dict(refund)

    def delete_refund(self, refund_id: str) -> None:
        with self._lock:
            self._refunds.pop(refund_id, None)

    def set_order_refunded(self, order_id: str, refunded_cents: int) -> None:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                raise KeyError(order_id)
            order["refunded_cents"] = refunded_cents

    def seed_order(self, order: dict[str, Any]) -> None:
        if not isinstance(order, dict):
            raise ValueError("order must be a dict")
        order_id = order.get("order_id")
        paid_cents = order.get("paid_cents")
        refunded_cents = order.get("refunded_cents", 0)
        currency = order.get("currency")
        status = order.get("status")
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id must be a non-empty string")
        if isinstance(paid_cents, bool) or not isinstance(paid_cents, int) or paid_cents <= 0:
            raise ValueError("paid_cents must be a positive integer")
        if (
            isinstance(refunded_cents, bool)
            or not isinstance(refunded_cents, int)
            or refunded_cents < 0
            or refunded_cents > paid_cents
        ):
            raise ValueError("refunded_cents must be between 0 and paid_cents")
        if not isinstance(currency, str) or _CURRENCY.fullmatch(currency) is None:
            raise ValueError("currency must be three uppercase letters")
        if status not in _ORDER_STATUSES:
            raise ValueError("status must be paid, closed or unpaid")
        snapshot = {
            "order_id": order_id.strip(),
            "paid_cents": paid_cents,
            "refunded_cents": refunded_cents,
            "currency": currency,
            "status": status,
        }
        with self._lock:
            self._orders[snapshot["order_id"]] = snapshot


_DEFAULT_STORE = MemoryStore()


def get_default_store() -> MemoryStore:
    return _DEFAULT_STORE


def _message_id(record: Any) -> str | None:
    if isinstance(record, dict):
        value = record.get("messageId")
        if isinstance(value, str) and value.strip():
            return value
    return None


def _decode(body: Any) -> _Event:
    if not isinstance(body, str):
        raise _BadInput("body must be a JSON string")
    try:
        payload = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise _BadInput("body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise _BadInput("body must be a JSON object")

    texts: dict[str, str] = {}
    for field in ("event_id", "refund_id", "order_id"):
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise _BadInput(f"{field} must be a non-empty string")
        texts[field] = value.strip()

    action = payload.get("action")
    if not isinstance(action, str) or action not in _ACTIONS:
        raise _BadInput("unknown action")

    amount = payload.get("amount_cents")
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        raise _BadInput("amount_cents must be a positive integer")

    currency = payload.get("currency")
    if not isinstance(currency, str) or _CURRENCY.fullmatch(currency) is None:
        raise _BadInput("currency must be three uppercase ASCII letters")

    return _Event(
        event_id=texts["event_id"],
        refund_id=texts["refund_id"],
        order_id=texts["order_id"],
        amount_cents=amount,
        currency=currency,
        action=action,
    )


def _refunded_cents(order: dict[str, Any]) -> int:
    value = order.get("refunded_cents")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _RuleBroken("invalid order snapshot")
    return value


def _matching_pending_refund(refund: Any, event: _Event) -> dict[str, Any]:
    if not isinstance(refund, dict):
        raise _RuleBroken("refund does not exist")
    if (
        refund.get("order_id") != event.order_id
        or refund.get("amount_cents") != event.amount_cents
        or refund.get("currency") != event.currency
    ):
        raise _RuleBroken("refund payload does not match")
    if refund.get("status") != "pending":
        raise _RuleBroken("illegal refund transition")
    return refund


def _plan(
    event: _Event,
    order: dict[str, Any] | None,
    refund: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any] | None, int, int]:
    """Return (new_refund, previous_refund, old_total, new_total)."""

    if event.action == "create":
        if not isinstance(order, dict):
            raise _RuleBroken("order does not exist")
        if order.get("status") != "paid":
            raise _RuleBroken("order is not paid")
        if order.get("currency") != event.currency:
            raise _RuleBroken("currency mismatch")
        if refund is not None:
            raise _RuleBroken("refund_id already exists")
        paid = order.get("paid_cents")
        if isinstance(paid, bool) or not isinstance(paid, int) or paid <= 0:
            raise _RuleBroken("invalid order snapshot")
        old_total = _refunded_cents(order)
        if event.amount_cents > paid - old_total:
            raise _RuleBroken("refund exceeds paid amount")
        new_refund = {
            "refund_id": event.refund_id,
            "order_id": event.order_id,
            "amount_cents": event.amount_cents,
            "currency": event.currency,
            "status": "pending",
        }
        return new_refund, None, old_total, old_total + event.amount_cents

    if event.action == "confirm":
        if not isinstance(order, dict):
            raise _RuleBroken("order does not exist")
        if order.get("status") != "paid" or order.get("currency") != event.currency:
            raise _RuleBroken("order cannot confirm this refund")
        pending = _matching_pending_refund(refund, event)
        old_total = _refunded_cents(order)
        updated = dict(pending)
        updated["status"] = "confirmed"
        return updated, dict(pending), old_total, old_total

    if event.action == "cancel":
        if not isinstance(order, dict):
            raise _RuleBroken("order does not exist")
        pending = _matching_pending_refund(refund, event)
        old_total = _refunded_cents(order)
        if old_total < event.amount_cents:
            raise _RuleBroken("not enough reserved refund amount")
        updated = dict(pending)
        updated["status"] = "cancelled"
        return updated, dict(pending), old_total, old_total - event.amount_cents

    raise _RuleBroken("unsupported action")


class _BatchProcessor:
    def __init__(self, store: Any) -> None:
        self.store = store

    def _commit(
        self,
        event: _Event,
        new_refund: dict[str, Any],
        previous_refund: dict[str, Any] | None,
        old_total: int,
        new_total: int,
    ) -> None:
        """Apply all writes, undoing every attempted step if one raises."""

        if event.action == "create":
            steps = [
                (
                    lambda: self.store.set_order_refunded(event.order_id, new_total),
                    lambda: self.store.set_order_refunded(event.order_id, old_total),
                ),
                (
                    lambda: self.store.put_refund(dict(new_refund)),
                    lambda: self.store.delete_refund(event.refund_id),
                ),
            ]
        elif event.action == "confirm":
            steps = [
                (
                    lambda: self.store.put_refund(dict(new_refund)),
                    lambda: self.store.put_refund(dict(previous_refund))
                    if previous_refund is not None
                    else self.store.delete_refund(event.refund_id),
                )
            ]
        else:
            steps = [
                (
                    lambda: self.store.put_refund(dict(new_refund)),
                    lambda: self.store.put_refund(dict(previous_refund))
                    if previous_refund is not None
                    else self.store.delete_refund(event.refund_id),
                ),
                (
                    lambda: self.store.set_order_refunded(event.order_id, new_total),
                    lambda: self.store.set_order_refunded(event.order_id, old_total),
                ),
            ]

        try:
            for apply_step, _ in steps:
                apply_step()
        except Exception:
            for _, undo_step in reversed(steps):
                try:
                    undo_step()
                except Exception:
                    pass
            raise

    def run(self, records: list[Any]) -> dict[str, Any]:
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

            try:
                event = _decode(record.get("body"))
            except Exception:
                fail(message_id)
                continue

            try:
                already = self.store.is_event_claimed(event.event_id)
            except Exception:
                fail(message_id)
                continue
            if already:
                duplicates += 1
                touch(event.order_id, event.refund_id)
                continue

            try:
                order = self.store.get_order(event.order_id)
                refund = self.store.get_refund(event.refund_id)
                plan = _plan(event, order, refund)
            except Exception:
                fail(message_id)
                continue

            try:
                claimed = self.store.claim_event(event.event_id)
            except Exception:
                fail(message_id)
                continue
            if not claimed:
                duplicates += 1
                touch(event.order_id, event.refund_id)
                continue

            try:
                self._commit(event, *plan)
            except Exception:
                try:
                    self.store.release_event(event.event_id)
                except Exception:
                    pass
                fail(message_id)
                continue

            processed += 1
            touch(event.order_id, event.refund_id)

        refunds: dict[str, dict[str, Any]] = {}
        for refund_id in refund_order:
            try:
                snapshot = self.store.get_refund(refund_id)
            except Exception:
                snapshot = None
            if snapshot is not None:
                refunds[refund_id] = snapshot

        orders: dict[str, dict[str, Any]] = {}
        for order_id in order_order:
            try:
                snapshot = self.store.get_order(order_id)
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


def handler(event: dict, context: object | None = None) -> dict:
    if not isinstance(event, dict):
        raise ValueError("event must be a dict")
    records = event.get("Records", [])
    if not isinstance(records, list):
        raise ValueError("Records must be a list")
    store = getattr(context, "store", None)
    if store is None:
        store = _DEFAULT_STORE
    return _BatchProcessor(store).run(records)
