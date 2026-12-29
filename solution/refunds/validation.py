"""Validation and normalization for one refund-event body."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Final

ACTIONS: Final[frozenset[str]] = frozenset({"create", "confirm", "cancel"})
_CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")


class ValidationError(ValueError):
    """Raised when a record or event body violates the public input contract."""


@dataclass(frozen=True, slots=True)
class RefundEvent:
    event_id: str
    refund_id: str
    order_id: str
    amount_cents: int
    currency: str
    action: str


def _required_text(payload: dict[str, Any], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string")
    return value.strip()


def parse_body(body: Any) -> RefundEvent:
    """Decode and validate a JSON body, normalizing identifier whitespace."""

    if not isinstance(body, str):
        raise ValidationError("body must be a JSON string")
    try:
        payload = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise ValidationError("body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValidationError("body must be a JSON object")

    event_id = _required_text(payload, "event_id")
    refund_id = _required_text(payload, "refund_id")
    order_id = _required_text(payload, "order_id")

    action = payload.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        raise ValidationError("action must be create, confirm or cancel")

    amount_cents = payload.get("amount_cents")
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents <= 0:
        raise ValidationError("amount_cents must be a positive integer")

    currency = payload.get("currency")
    if not isinstance(currency, str) or _CURRENCY_PATTERN.fullmatch(currency) is None:
        raise ValidationError("currency must be three uppercase ASCII letters")

    return RefundEvent(
        event_id=event_id,
        refund_id=refund_id,
        order_id=order_id,
        amount_cents=amount_cents,
        currency=currency,
        action=action,
    )
