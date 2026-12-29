"""Pure refund state-machine and refundable-amount rules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .validation import RefundEvent

PENDING = "pending"
CONFIRMED = "confirmed"
CANCELLED = "cancelled"
PAID = "paid"


class BusinessRuleError(ValueError):
    """Raised when a well-formed event violates a business rule."""


@dataclass(frozen=True, slots=True)
class RefundPlan:
    """State changes calculated before the event is claimed and persisted."""

    event: RefundEvent
    new_refund: dict[str, Any]
    previous_refund: dict[str, Any] | None
    new_order_refunded_cents: int
    previous_order_refunded_cents: int


def _require_paid_order(order: Any, event: RefundEvent) -> None:
    if not isinstance(order, dict):
        raise BusinessRuleError("order does not exist")
    if order.get("status") != PAID:
        raise BusinessRuleError("order is not paid")
    if order.get("currency") != event.currency:
        raise BusinessRuleError("currency does not match the order")


def _order_paid_cents(order: dict[str, Any]) -> int:
    value = order.get("paid_cents")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise BusinessRuleError("order snapshot has invalid paid_cents")
    return value


def _order_refunded_cents(order: dict[str, Any]) -> int:
    value = order.get("refunded_cents")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BusinessRuleError("order snapshot has invalid refunded_cents")
    return value


def _require_pending_refund(refund: Any, event: RefundEvent) -> dict[str, Any]:
    if not isinstance(refund, dict):
        raise BusinessRuleError("refund does not exist")
    if (
        refund.get("order_id") != event.order_id
        or refund.get("amount_cents") != event.amount_cents
        or refund.get("currency") != event.currency
    ):
        raise BusinessRuleError("refund details do not match the event")
    if refund.get("status") != PENDING:
        raise BusinessRuleError("refund is not pending; the transition is illegal")
    return refund


def plan_operation(
    event: RefundEvent,
    order: dict[str, Any] | None,
    refund: dict[str, Any] | None,
) -> RefundPlan:
    """Validate business rules and return the exact persistence plan.

    ``order.refunded_cents`` is the reserved total of pending and confirmed
    refunds.  Creation reserves amount, confirmation changes only the refund
    status, and cancellation releases the reservation.
    """

    if event.action == "create":
        _require_paid_order(order, event)
        assert isinstance(order, dict)
        if refund is not None:
            raise BusinessRuleError("a refund with this refund_id already exists")
        paid_cents = _order_paid_cents(order)
        refunded_cents = _order_refunded_cents(order)
        if event.amount_cents > paid_cents - refunded_cents:
            raise BusinessRuleError("refund would exceed the paid amount")
        new_refund = {
            "refund_id": event.refund_id,
            "order_id": event.order_id,
            "amount_cents": event.amount_cents,
            "currency": event.currency,
            "status": PENDING,
        }
        return RefundPlan(
            event=event,
            new_refund=new_refund,
            previous_refund=None,
            new_order_refunded_cents=refunded_cents + event.amount_cents,
            previous_order_refunded_cents=refunded_cents,
        )

    if event.action == "confirm":
        _require_paid_order(order, event)
        assert isinstance(order, dict)
        pending = _require_pending_refund(refund, event)
        refunded_cents = _order_refunded_cents(order)
        updated = dict(pending)
        updated["status"] = CONFIRMED
        return RefundPlan(
            event=event,
            new_refund=updated,
            previous_refund=dict(pending),
            new_order_refunded_cents=refunded_cents,
            previous_order_refunded_cents=refunded_cents,
        )

    if event.action == "cancel":
        if not isinstance(order, dict):
            raise BusinessRuleError("order does not exist")
        pending = _require_pending_refund(refund, event)
        refunded_cents = _order_refunded_cents(order)
        if refunded_cents < event.amount_cents:
            raise BusinessRuleError("order has not reserved enough refunded amount")
        updated = dict(pending)
        updated["status"] = CANCELLED
        return RefundPlan(
            event=event,
            new_refund=updated,
            previous_refund=dict(pending),
            new_order_refunded_cents=refunded_cents - event.amount_cents,
            previous_order_refunded_cents=refunded_cents,
        )

    raise BusinessRuleError("unsupported action")
