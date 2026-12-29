"""Adapter between the batch gateway and the documented store protocol.

It centralizes idempotency-ledger calls and compensates partial persistence if
a write fails after the event has been claimed.  The compensation is best
effort: a rollback failure is suppressed so the original write error still
reaches the gateway, which records the record as failed and tries to release
the claim.
"""

from __future__ import annotations

from typing import Any, Protocol

from .state_machine import RefundPlan


class RefundStoreProtocol(Protocol):
    def is_event_claimed(self, event_id: str) -> bool: ...

    def claim_event(self, event_id: str) -> bool: ...

    def release_event(self, event_id: str) -> None: ...

    def get_order(self, order_id: str) -> dict[str, Any] | None: ...

    def get_refund(self, refund_id: str) -> dict[str, Any] | None: ...

    def put_refund(self, refund: dict[str, Any]) -> None: ...

    def delete_refund(self, refund_id: str) -> None: ...

    def set_order_refunded(self, order_id: str, refunded_cents: int) -> None: ...


class RefundStorage:
    """Idempotency-aware persistence adapter for one handler invocation."""

    def __init__(self, store: RefundStoreProtocol) -> None:
        self._store = store

    def is_event_claimed(self, event_id: str) -> bool:
        return self._store.is_event_claimed(event_id)

    def claim_event(self, event_id: str) -> bool:
        return self._store.claim_event(event_id)

    def release_event(self, event_id: str) -> None:
        self._store.release_event(event_id)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        return self._store.get_order(order_id)

    def get_refund(self, refund_id: str) -> dict[str, Any] | None:
        return self._store.get_refund(refund_id)

    def apply_plan(self, plan: RefundPlan) -> None:
        action = plan.event.action
        if action == "create":
            self._apply_create(plan)
        elif action == "confirm":
            self._apply_confirm(plan)
        elif action == "cancel":
            self._apply_cancel(plan)
        else:
            raise ValueError(f"unsupported action: {action}")

    def _apply_create(self, plan: RefundPlan) -> None:
        order_id = plan.event.order_id
        try:
            self._store.set_order_refunded(order_id, plan.new_order_refunded_cents)
            self._store.put_refund(dict(plan.new_refund))
        except Exception:
            self._restore_refund(plan.previous_refund, plan.event.refund_id)
            self._restore_order(order_id, plan.previous_order_refunded_cents)
            raise

    def _apply_confirm(self, plan: RefundPlan) -> None:
        try:
            self._store.put_refund(dict(plan.new_refund))
        except Exception:
            self._restore_refund(plan.previous_refund, plan.event.refund_id)
            raise

    def _apply_cancel(self, plan: RefundPlan) -> None:
        order_id = plan.event.order_id
        try:
            self._store.put_refund(dict(plan.new_refund))
            self._store.set_order_refunded(order_id, plan.new_order_refunded_cents)
        except Exception:
            self._restore_refund(plan.previous_refund, plan.event.refund_id)
            self._restore_order(order_id, plan.previous_order_refunded_cents)
            raise

    def _restore_refund(self, previous: dict[str, Any] | None, refund_id: str) -> None:
        try:
            if previous is None:
                self._store.delete_refund(refund_id)
            else:
                self._store.put_refund(dict(previous))
        except Exception:
            pass

    def _restore_order(self, order_id: str, refunded_cents: int) -> None:
        try:
            self._store.set_order_refunded(order_id, refunded_cents)
        except Exception:
            pass
