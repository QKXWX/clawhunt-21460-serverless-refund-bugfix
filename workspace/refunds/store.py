"""In-memory store used by local runs and the basic tests.

The store implements the persistence primitives described in task.md.  It is
deliberately a low-level store: business rules such as order eligibility,
refund transitions and cumulative refund limits belong in the handler.
"""

from __future__ import annotations

import re
from threading import Lock
from typing import Any

_ORDER_STATUSES = frozenset({"paid", "closed", "unpaid"})
_CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")


class MemoryStore:
    """Thread-safe in-memory implementation of the documented store protocol."""

    def __init__(self) -> None:
        self._claimed_events: set[str] = set()
        self._orders: dict[str, dict[str, Any]] = {}
        self._refunds: dict[str, dict[str, Any]] = {}
        self._lock = Lock()

    def is_event_claimed(self, event_id: str) -> bool:
        with self._lock:
            return event_id in self._claimed_events

    def claim_event(self, event_id: str) -> bool:
        with self._lock:
            if event_id in self._claimed_events:
                return False
            self._claimed_events.add(event_id)
            return True

    def release_event(self, event_id: str) -> None:
        with self._lock:
            self._claimed_events.discard(event_id)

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
        """Insert or replace a synthetic order for demos and tests.

        This helper is not part of the handler's business flow; it exists so
        local runs can start with an order that was paid elsewhere.
        """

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
        if not isinstance(currency, str) or _CURRENCY_PATTERN.fullmatch(currency) is None:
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
    """Return the process-wide default store used when no context store is given."""

    return _DEFAULT_STORE
