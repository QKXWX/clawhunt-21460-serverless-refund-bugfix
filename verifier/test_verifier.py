"""Independent behaviour tests for the refunds defect-fix task."""

from __future__ import annotations

import random
import unittest
import uuid
from types import SimpleNamespace
from typing import Any

from support import (
    VerifierStore,
    handler,
    make_order,
    make_record,
    oracle_batch,
    valid_body,
)

import refunds


def context_for(store: VerifierStore) -> SimpleNamespace:
    return SimpleNamespace(store=store)


def create_record(
    message_id: str,
    event_id: str,
    refund_id: str,
    order_id: str,
    amount_cents: int,
    currency: str = "CNY",
) -> dict[str, Any]:
    return make_record(message_id, valid_body(event_id, refund_id, order_id, amount_cents, currency, "create"))


def confirm_record(
    message_id: str,
    event_id: str,
    refund_id: str,
    order_id: str,
    amount_cents: int,
    currency: str = "CNY",
) -> dict[str, Any]:
    return make_record(message_id, valid_body(event_id, refund_id, order_id, amount_cents, currency, "confirm"))


def cancel_record(
    message_id: str,
    event_id: str,
    refund_id: str,
    order_id: str,
    amount_cents: int,
    currency: str = "CNY",
) -> dict[str, Any]:
    return make_record(message_id, valid_body(event_id, refund_id, order_id, amount_cents, currency, "cancel"))


def refund_snapshot(
    refund_id: str,
    order_id: str,
    amount_cents: int,
    currency: str = "CNY",
    status: str = "pending",
) -> dict[str, Any]:
    return {
        "refund_id": refund_id,
        "order_id": order_id,
        "amount_cents": amount_cents,
        "currency": currency,
        "status": status,
    }


class FaultyStore(VerifierStore):
    """Store wrapper for deterministic claim and write failures."""

    def __init__(self) -> None:
        super().__init__()
        self._claim_failures: set[str] = set()
        self._write_rules: list[dict[str, Any]] = []

    def arm_claim_failure(self, event_id: str) -> None:
        self._claim_failures.add(event_id)

    def arm_write_failure(self, *, order_id: str, refund_id: str, skip_successes: int = 1) -> None:
        """Fail a matching write after ``skip_successes`` matching writes.

        The rule matches either the order id or the refund id, so it fails the
        second persistence write of a create or cancel operation regardless of
        the order in which a correct implementation performs its two writes.
        """

        self._write_rules.append(
            {
                "order_id": order_id,
                "refund_id": refund_id,
                "skip": skip_successes,
                "active": True,
            }
        )

    def _maybe_fail_write(self, *, order_id: str | None = None, refund_id: str | None = None) -> None:
        for rule in self._write_rules:
            if not rule["active"]:
                continue
            matches_order = order_id is not None and order_id == rule["order_id"]
            matches_refund = refund_id is not None and refund_id == rule["refund_id"]
            if not (matches_order or matches_refund):
                continue
            if rule["skip"] > 0:
                rule["skip"] -= 1
                return
            rule["active"] = False
            raise RuntimeError("simulated storage write failure")

    def claim_event(self, event_id: str) -> bool:
        if event_id in self._claim_failures:
            self._claim_failures.remove(event_id)
            raise RuntimeError("simulated claim failure")
        return super().claim_event(event_id)

    def put_refund(self, refund: dict[str, Any]) -> None:
        self._maybe_fail_write(order_id=refund.get("order_id"), refund_id=refund.get("refund_id"))
        super().put_refund(refund)

    def delete_refund(self, refund_id: str) -> None:
        self._maybe_fail_write(refund_id=refund_id)
        super().delete_refund(refund_id)

    def set_order_refunded(self, order_id: str, refunded_cents: int) -> None:
        self._maybe_fail_write(order_id=order_id)
        super().set_order_refunded(order_id, refunded_cents)


class VerifierTests(unittest.TestCase):
    def test_empty_batch_returns_zeroes(self) -> None:
        store = VerifierStore()
        result = handler({"Records": []}, context_for(store))
        self.assertEqual(
            result,
            {
                "processed": 0,
                "duplicates": 0,
                "failed": 0,
                "refunds": {},
                "orders": {},
                "batchItemFailures": [],
            },
        )

    def test_create_confirm_and_partial_refunds(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-main", 10000))
        records = [
            create_record("m1", "e1", "rf-1", "ord-main", 3000),
            create_record("m2", "e2", "rf-2", "ord-main", 2500),
            confirm_record("m3", "e3", "rf-1", "ord-main", 3000),
            confirm_record("m4", "e4", "rf-2", "ord-main", 2500),
        ]
        result = handler({"Records": records}, context_for(store))
        expected = {
            "processed": 4,
            "duplicates": 0,
            "failed": 0,
            "refunds": {
                "rf-1": refund_snapshot("rf-1", "ord-main", 3000, status="confirmed"),
                "rf-2": refund_snapshot("rf-2", "ord-main", 2500, status="confirmed"),
            },
            "orders": {"ord-main": make_order("ord-main", 10000, refunded_cents=5500)},
            "batchItemFailures": [],
        }
        self.assertEqual(result, expected)
        self.assertEqual(store.get_order("ord-main"), expected["orders"]["ord-main"])
        self.assertEqual(store.get_refund("rf-1"), expected["refunds"]["rf-1"])

    def test_pending_refunds_reserve_capacity_and_cancel_releases_it(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-cap", 1000))
        records = [
            create_record("m1", "e1", "rf-a", "ord-cap", 600),
            create_record("m2", "e2", "rf-b", "ord-cap", 400),
            create_record("m3", "e3", "rf-c", "ord-cap", 1),
            cancel_record("m4", "e4", "rf-a", "ord-cap", 600),
            confirm_record("m5", "e5", "rf-a", "ord-cap", 600),
            create_record("m6", "e6", "rf-c", "ord-cap", 600),
            confirm_record("m7", "e7", "rf-b", "ord-cap", 400),
            confirm_record("m8", "e8", "rf-c", "ord-cap", 600),
        ]
        result = handler({"Records": records}, context_for(store))
        expected = {
            "processed": 6,
            "duplicates": 0,
            "failed": 2,
            "refunds": {
                "rf-a": refund_snapshot("rf-a", "ord-cap", 600, status="cancelled"),
                "rf-b": refund_snapshot("rf-b", "ord-cap", 400, status="confirmed"),
                "rf-c": refund_snapshot("rf-c", "ord-cap", 600, status="confirmed"),
            },
            "orders": {"ord-cap": make_order("ord-cap", 1000, refunded_cents=1000)},
            "batchItemFailures": [{"itemIdentifier": "m3"}, {"itemIdentifier": "m5"}],
        }
        self.assertEqual(result, expected)
        self.assertFalse(store.is_event_claimed("e3"))
        self.assertFalse(store.is_event_claimed("e5"))

    def test_duplicate_event_ids_in_same_batch_and_across_calls(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-dup", 5000))
        create = create_record("m1", "e-create", "rf-1", "ord-dup", 1200)
        records = [
            create,
            create_record("m2", "e-create", "rf-1", "ord-dup", 1200),
            create_record("m3", "e-create", "rf-other", "ord-unknown", 999),
            confirm_record("m4", "e-confirm", "rf-1", "ord-dup", 1200),
        ]
        first = handler({"Records": records}, context_for(store))
        expected_state = {
            "refunds": {"rf-1": refund_snapshot("rf-1", "ord-dup", 1200, status="confirmed")},
            "orders": {"ord-dup": make_order("ord-dup", 5000, refunded_cents=1200)},
        }
        self.assertEqual(
            first,
            {
                "processed": 2,
                "duplicates": 2,
                "failed": 0,
                "refunds": expected_state["refunds"],
                "orders": expected_state["orders"],
                "batchItemFailures": [],
            },
        )
        self.assertEqual(store.refund_ids(), {"rf-1"})

        retry = handler({"Records": records}, context_for(store))
        self.assertEqual(
            retry,
            {
                "processed": 0,
                "duplicates": 4,
                "failed": 0,
                "refunds": expected_state["refunds"],
                "orders": expected_state["orders"],
                "batchItemFailures": [],
            },
        )
        self.assertTrue(store.is_event_claimed("e-create"))
        self.assertTrue(store.is_event_claimed("e-confirm"))

    def test_illegal_transitions_fail_and_failed_event_ids_are_reusable(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-state", 1000))
        setup = [
            create_record("s1", "e1", "rf-a", "ord-state", 300),
            confirm_record("s2", "e2", "rf-a", "ord-state", 300),
            create_record("s3", "e3", "rf-b", "ord-state", 200),
            cancel_record("s4", "e4", "rf-b", "ord-state", 200),
        ]
        setup_result = handler({"Records": setup}, context_for(store))
        self.assertEqual(setup_result["processed"], 4)
        self.assertEqual(setup_result["failed"], 0)
        self.assertEqual(store.get_order("ord-state")["refunded_cents"], 300)

        illegal = [
            confirm_record("m5", "e5", "rf-a", "ord-state", 300),
            cancel_record("m6", "e6", "rf-a", "ord-state", 300),
            confirm_record("m7", "e7", "rf-b", "ord-state", 200),
            cancel_record("m8", "e8", "rf-b", "ord-state", 200),
        ]
        bad = handler({"Records": illegal}, context_for(store))
        self.assertEqual(
            bad,
            {
                "processed": 0,
                "duplicates": 0,
                "failed": 4,
                "refunds": {},
                "orders": {},
                "batchItemFailures": [
                    {"itemIdentifier": "m5"},
                    {"itemIdentifier": "m6"},
                    {"itemIdentifier": "m7"},
                    {"itemIdentifier": "m8"},
                ],
            },
        )
        for event_id in ("e5", "e6", "e7", "e8"):
            self.assertFalse(store.is_event_claimed(event_id))

        reuse = [
            create_record("m9", "e5", "rf-c", "ord-state", 100),
            confirm_record("m10", "e6", "rf-c", "ord-state", 100),
            create_record("m11", "e7", "rf-d", "ord-state", 50),
            cancel_record("m12", "e8", "rf-d", "ord-state", 50),
        ]
        reused = handler({"Records": reuse}, context_for(store))
        self.assertEqual(
            reused,
            {
                "processed": 4,
                "duplicates": 0,
                "failed": 0,
                "refunds": {
                    "rf-c": refund_snapshot("rf-c", "ord-state", 100, status="confirmed"),
                    "rf-d": refund_snapshot("rf-d", "ord-state", 50, status="cancelled"),
                },
                "orders": {"ord-state": make_order("ord-state", 1000, refunded_cents=400)},
                "batchItemFailures": [],
            },
        )

    def test_over_refund_is_rejected_and_exact_remaining_is_allowed(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-over", 1000))
        records = [
            create_record("m1", "e1", "rf-1", "ord-over", 600),
            create_record("m2", "e2", "rf-2", "ord-over", 500),
            create_record("m3", "e3", "rf-3", "ord-over", 400),
            create_record("m4", "e4", "rf-4", "ord-over", 1),
            confirm_record("m5", "e5", "rf-1", "ord-over", 600),
            confirm_record("m6", "e6", "rf-3", "ord-over", 400),
        ]
        result = handler({"Records": records}, context_for(store))
        self.assertEqual(
            result,
            {
                "processed": 4,
                "duplicates": 0,
                "failed": 2,
                "refunds": {
                    "rf-1": refund_snapshot("rf-1", "ord-over", 600, status="confirmed"),
                    "rf-3": refund_snapshot("rf-3", "ord-over", 400, status="confirmed"),
                },
                "orders": {"ord-over": make_order("ord-over", 1000, refunded_cents=1000)},
                "batchItemFailures": [{"itemIdentifier": "m2"}, {"itemIdentifier": "m4"}],
            },
        )
        self.assertIsNone(store.get_refund("rf-2"))
        self.assertIsNone(store.get_refund("rf-4"))
        self.assertFalse(store.is_event_claimed("e2"))
        self.assertFalse(store.is_event_claimed("e4"))

    def test_order_eligibility_and_currency_mismatch(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-paid", 5000, "CNY"))
        store.seed_order(make_order("ord-closed", 5000, "CNY", "closed"))
        store.seed_order(make_order("ord-unpaid", 5000, "CNY", "unpaid"))
        store.seed_order(make_order("ord-usd", 5000, "USD"))
        records = [
            create_record("m-closed", "e1", "rf-closed", "ord-closed", 100),
            create_record("m-unpaid", "e2", "rf-unpaid", "ord-unpaid", 100),
            create_record("m-missing", "e3", "rf-missing", "ord-missing", 100),
            create_record("m-wrong-cur", "e4", "rf-wrong", "ord-usd", 100, "CNY"),
            create_record("m-bad-cur-format", "e5", "rf-bad", "ord-paid", 100, "cny"),
            create_record("m-usd-ok", "e6", "rf-usd", "ord-usd", 100, "USD"),
            create_record("m-cny-ok", "e7", "rf-ok", "ord-paid", 100, "CNY"),
        ]
        result = handler({"Records": records}, context_for(store))
        self.assertEqual(
            result,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 5,
                "refunds": {
                    "rf-usd": refund_snapshot("rf-usd", "ord-usd", 100, "USD"),
                    "rf-ok": refund_snapshot("rf-ok", "ord-paid", 100, "CNY"),
                },
                "orders": {
                    "ord-usd": make_order("ord-usd", 5000, "USD", refunded_cents=100),
                    "ord-paid": make_order("ord-paid", 5000, "CNY", refunded_cents=100),
                },
                "batchItemFailures": [
                    {"itemIdentifier": "m-closed"},
                    {"itemIdentifier": "m-unpaid"},
                    {"itemIdentifier": "m-missing"},
                    {"itemIdentifier": "m-wrong-cur"},
                    {"itemIdentifier": "m-bad-cur-format"},
                ],
            },
        )
        self.assertEqual(store.get_order("ord-closed")["refunded_cents"], 0)
        self.assertEqual(store.get_order("ord-unpaid")["refunded_cents"], 0)
        self.assertEqual(store.refund_ids(), {"rf-usd", "rf-ok"})
        for event_id in ("e1", "e2", "e3", "e4", "e5"):
            self.assertFalse(store.is_event_claimed(event_id))

    def test_duplicate_refund_id_create_is_a_business_conflict(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-conflict", 5000))
        first = handler(
            {"Records": [create_record("m1", "e1", "rf-1", "ord-conflict", 1000)]},
            context_for(store),
        )
        self.assertEqual(first["processed"], 1)
        self.assertEqual(first["orders"]["ord-conflict"]["refunded_cents"], 1000)

        second = handler(
            {
                "Records": [
                    create_record("m2", "e2", "rf-1", "ord-conflict", 1500),
                    create_record("m3", "e3", "rf-1", "ord-conflict", 1000),
                    create_record("m4", "e2", "rf-2", "ord-conflict", 500),
                ]
            },
            context_for(store),
        )
        self.assertEqual(
            second,
            {
                "processed": 1,
                "duplicates": 0,
                "failed": 2,
                "refunds": {
                    "rf-2": refund_snapshot("rf-2", "ord-conflict", 500),
                },
                "orders": {"ord-conflict": make_order("ord-conflict", 5000, refunded_cents=1500)},
                "batchItemFailures": [{"itemIdentifier": "m2"}, {"itemIdentifier": "m3"}],
            },
        )
        self.assertTrue(store.is_event_claimed("e2"))
        self.assertFalse(store.is_event_claimed("e3"))

    def test_invalid_amounts_are_rejected(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-amount", 5000))
        records = [
            create_record("m-ok1", "e-ok1", "rf-ok1", "ord-amount", 100),
            create_record("m-zero", "e-zero", "rf-z", "ord-amount", 0),
            create_record("m-neg", "e-neg", "rf-n", "ord-amount", -5),
            create_record("m-float", "e-float", "rf-f", "ord-amount", 1.5),  # type: ignore[arg-type]
            create_record("m-bool", "e-bool", "rf-b", "ord-amount", True),  # type: ignore[arg-type]
            make_record("m-str", valid_body("e-str", "rf-s", "ord-amount", "100", "CNY", "create")),
            make_record("m-none", valid_body("e-none", "rf-null", "ord-amount", None, "CNY", "create")),
            confirm_record("m-ok2", "e-ok2", "rf-ok1", "ord-amount", 100),
        ]
        result = handler({"Records": records}, context_for(store))
        self.assertEqual(
            result,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 6,
                "refunds": {"rf-ok1": refund_snapshot("rf-ok1", "ord-amount", 100, status="confirmed")},
                "orders": {"ord-amount": make_order("ord-amount", 5000, refunded_cents=100)},
                "batchItemFailures": [
                    {"itemIdentifier": "m-zero"},
                    {"itemIdentifier": "m-neg"},
                    {"itemIdentifier": "m-float"},
                    {"itemIdentifier": "m-bool"},
                    {"itemIdentifier": "m-str"},
                    {"itemIdentifier": "m-none"},
                ],
            },
        )
        self.assertEqual(store.refund_ids(), {"rf-ok1"})
        for event_id in ("e-zero", "e-neg", "e-float", "e-bool", "e-str", "e-none"):
            self.assertFalse(store.is_event_claimed(event_id))

    def test_malformed_records_are_isolated_and_failed_message_ids_deduplicated(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-msg", 5000))
        missing_action = {
            "event_id": "e-missing-action",
            "refund_id": "rf-missing-action",
            "order_id": "ord-msg",
            "amount_cents": 100,
            "currency": "CNY",
        }
        missing_refund = {
            "event_id": "e-missing-refund",
            "order_id": "ord-msg",
            "amount_cents": 100,
            "currency": "CNY",
            "action": "create",
        }
        missing_event = {
            "refund_id": "rf-missing-event",
            "order_id": "ord-msg",
            "amount_cents": 100,
            "currency": "CNY",
            "action": "create",
        }
        records: list[Any] = [
            create_record("m-good-1", "e-good-1", "rf-good-1", "ord-msg", 100),
            make_record("m-bad-json", "{not valid json"),
            make_record("m-array-body", "[1, 2, 3]"),
            make_record("m-missing-action", missing_action),
            make_record("m-missing-refund", missing_refund),
            make_record("m-missing-event", missing_event),
            make_record("m-unknown-action", valid_body("e-unknown", "rf-unknown", "ord-msg", 100, "CNY", "refund")),
            make_record("m-dup-fail", "{bad one"),
            make_record("m-dup-fail", "[also bad"),
            make_record(None, valid_body("e-no-msg", "rf-no-msg", "ord-msg", 100)),
            make_record(123, valid_body("e-num-msg", "rf-num-msg", "ord-msg", 100)),
            "not-a-record",
            {"messageId": "m-bad-body", "body": 123},
            confirm_record("m-good-2", "e-good-2", "rf-good-1", "ord-msg", 100),
        ]
        result = handler({"Records": records}, context_for(store))
        expected_failures = [
            "m-bad-json",
            "m-array-body",
            "m-missing-action",
            "m-missing-refund",
            "m-missing-event",
            "m-unknown-action",
            "m-dup-fail",
            "m-bad-body",
        ]
        self.assertEqual(
            result,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 12,
                "refunds": {"rf-good-1": refund_snapshot("rf-good-1", "ord-msg", 100, status="confirmed")},
                "orders": {"ord-msg": make_order("ord-msg", 5000, refunded_cents=100)},
                "batchItemFailures": [{"itemIdentifier": item} for item in expected_failures],
            },
        )
        for event_id in ("e-missing-action", "e-missing-refund", "e-unknown", "e-no-msg", "e-num-msg"):
            self.assertFalse(store.is_event_claimed(event_id))

    def test_failed_events_do_not_consume_their_event_id(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-reuse", 5000))
        records = [
            make_record(
                "m-format-fail",
                {
                    "event_id": "e-format",
                    "refund_id": "rf-format",
                    "order_id": "ord-reuse",
                    "amount_cents": 100,
                    "action": "create",
                },
            ),
            create_record("m-format-ok", "e-format", "rf-format", "ord-reuse", 100),
            create_record("m-biz-fail", "e-biz", "rf-biz", "ord-reuse", 6000),
            create_record("m-biz-ok", "e-biz", "rf-biz-ok", "ord-reuse", 200),
            make_record(
                "m-missing",
                {
                    "event_id": "e-missing",
                    "refund_id": "rf-missing",
                    "order_id": "ord-reuse",
                    "amount_cents": 100,
                    "currency": "CNY",
                },
            ),
            create_record("m-missing-ok", "e-missing", "rf-missing-ok", "ord-reuse", 50),
        ]
        result = handler({"Records": records}, context_for(store))
        self.assertEqual(
            result,
            {
                "processed": 3,
                "duplicates": 0,
                "failed": 3,
                "refunds": {
                    "rf-format": refund_snapshot("rf-format", "ord-reuse", 100),
                    "rf-biz-ok": refund_snapshot("rf-biz-ok", "ord-reuse", 200),
                    "rf-missing-ok": refund_snapshot("rf-missing-ok", "ord-reuse", 50),
                },
                "orders": {"ord-reuse": make_order("ord-reuse", 5000, refunded_cents=350)},
                "batchItemFailures": [
                    {"itemIdentifier": "m-format-fail"},
                    {"itemIdentifier": "m-biz-fail"},
                    {"itemIdentifier": "m-missing"},
                ],
            },
        )
        self.assertTrue(store.is_event_claimed("e-format"))
        self.assertTrue(store.is_event_claimed("e-biz"))
        self.assertTrue(store.is_event_claimed("e-missing"))
        self.assertIsNone(store.get_refund("rf-biz"))

    def test_confirm_and_cancel_payload_must_match_the_refund(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-a", 5000, "CNY"))
        store.seed_order(make_order("ord-b", 5000, "USD"))
        setup = [
            create_record("s1", "e1", "rf-a", "ord-a", 500, "CNY"),
            create_record("s2", "e2", "rf-b", "ord-a", 300, "CNY"),
        ]
        setup_result = handler({"Records": setup}, context_for(store))
        self.assertEqual(setup_result["processed"], 2)
        self.assertEqual(store.get_order("ord-a")["refunded_cents"], 800)

        bad = [
            confirm_record("m1", "e3", "rf-a", "ord-a", 600, "CNY"),
            confirm_record("m2", "e4", "rf-a", "ord-a", 500, "USD"),
            confirm_record("m3", "e5", "rf-a", "ord-b", 500, "CNY"),
            cancel_record("m4", "e6", "rf-b", "ord-a", 200, "CNY"),
            cancel_record("m5", "e7", "rf-b", "ord-a", 300, "USD"),
            cancel_record("m6", "e8", "rf-b", "ord-b", 300, "CNY"),
        ]
        bad_result = handler({"Records": bad}, context_for(store))
        self.assertEqual(
            bad_result,
            {
                "processed": 0,
                "duplicates": 0,
                "failed": 6,
                "refunds": {},
                "orders": {},
                "batchItemFailures": [{"itemIdentifier": f"m{i}"} for i in range(1, 7)],
            },
        )
        for event_id in ("e3", "e4", "e5", "e6", "e7", "e8"):
            self.assertFalse(store.is_event_claimed(event_id))

        good = [
            confirm_record("g1", "e9", "rf-a", "ord-a", 500, "CNY"),
            cancel_record("g2", "e10", "rf-b", "ord-a", 300, "CNY"),
        ]
        good_result = handler({"Records": good}, context_for(store))
        self.assertEqual(
            good_result,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 0,
                "refunds": {
                    "rf-a": refund_snapshot("rf-a", "ord-a", 500, status="confirmed"),
                    "rf-b": refund_snapshot("rf-b", "ord-a", 300, status="cancelled"),
                },
                "orders": {"ord-a": make_order("ord-a", 5000, refunded_cents=500)},
                "batchItemFailures": [],
            },
        )

    def test_confirmation_requires_paid_order_but_cancel_can_release(self) -> None:
        store = VerifierStore()
        store.seed_order(make_order("ord-c", 5000))
        store.seed_order(make_order("ord-d", 5000))
        setup = [
            create_record("s1", "e1", "rf-c", "ord-c", 200),
            create_record("s2", "e2", "rf-d", "ord-d", 300),
        ]
        setup_result = handler({"Records": setup}, context_for(store))
        self.assertEqual(setup_result["processed"], 2)
        store.set_order_status("ord-c", "closed")
        store.set_order_status("ord-d", "unpaid")

        records = [
            confirm_record("m1", "e3", "rf-c", "ord-c", 200),
            cancel_record("m2", "e4", "rf-c", "ord-c", 200),
            confirm_record("m3", "e5", "rf-d", "ord-d", 300),
            cancel_record("m4", "e6", "rf-d", "ord-d", 300),
        ]
        result = handler({"Records": records}, context_for(store))
        self.assertEqual(
            result,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 2,
                "refunds": {
                    "rf-c": refund_snapshot("rf-c", "ord-c", 200, status="cancelled"),
                    "rf-d": refund_snapshot("rf-d", "ord-d", 300, status="cancelled"),
                },
                "orders": {
                    "ord-c": make_order("ord-c", 5000, status="closed", refunded_cents=0),
                    "ord-d": make_order("ord-d", 5000, status="unpaid", refunded_cents=0),
                },
                "batchItemFailures": [{"itemIdentifier": "m1"}, {"itemIdentifier": "m3"}],
            },
        )
        self.assertFalse(store.is_event_claimed("e3"))
        self.assertFalse(store.is_event_claimed("e5"))

    def test_claim_failure_is_isolated_and_retryable(self) -> None:
        store = FaultyStore()
        store.seed_order(make_order("ord-claim", 5000))
        store.arm_claim_failure("e-claim")
        records = [
            create_record("m1", "e1", "rf-1", "ord-claim", 100),
            create_record("m2", "e-claim", "rf-2", "ord-claim", 200),
            create_record("m3", "e3", "rf-3", "ord-claim", 300),
        ]
        result = handler({"Records": records}, context_for(store))
        self.assertEqual(
            result,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 1,
                "refunds": {
                    "rf-1": refund_snapshot("rf-1", "ord-claim", 100),
                    "rf-3": refund_snapshot("rf-3", "ord-claim", 300),
                },
                "orders": {"ord-claim": make_order("ord-claim", 5000, refunded_cents=400)},
                "batchItemFailures": [{"itemIdentifier": "m2"}],
            },
        )
        self.assertFalse(store.is_event_claimed("e-claim"))
        self.assertIsNone(store.get_refund("rf-2"))

        retry = handler(
            {"Records": [create_record("m2", "e-claim", "rf-2", "ord-claim", 200)]},
            context_for(store),
        )
        self.assertEqual(
            retry,
            {
                "processed": 1,
                "duplicates": 0,
                "failed": 0,
                "refunds": {"rf-2": refund_snapshot("rf-2", "ord-claim", 200)},
                "orders": {"ord-claim": make_order("ord-claim", 5000, refunded_cents=600)},
                "batchItemFailures": [],
            },
        )

    def test_write_failure_rolls_back_and_releases_event_for_retry(self) -> None:
        store = FaultyStore()
        store.seed_order(make_order("ord-a", 5000))
        store.seed_order(make_order("ord-b", 5000))
        setup = [
            create_record("s1", "e-setup-a", "rf-ok", "ord-a", 100),
            create_record("s2", "e-setup-b", "rf-cancel", "ord-b", 300),
        ]
        setup_result = handler({"Records": setup}, context_for(store))
        self.assertEqual(setup_result["processed"], 2)
        self.assertEqual(setup_result["failed"], 0)

        store.arm_write_failure(order_id="ord-a", refund_id="rf-fail", skip_successes=1)
        store.arm_write_failure(order_id="ord-b", refund_id="rf-cancel", skip_successes=1)
        failing = [
            create_record("m-fail-create", "e-fail-create", "rf-fail", "ord-a", 200),
            cancel_record("m-fail-cancel", "e-fail-cancel", "rf-cancel", "ord-b", 300),
            create_record("m-after", "e-after", "rf-after", "ord-a", 50),
        ]
        result = handler({"Records": failing}, context_for(store))
        self.assertEqual(
            result,
            {
                "processed": 1,
                "duplicates": 0,
                "failed": 2,
                "refunds": {"rf-after": refund_snapshot("rf-after", "ord-a", 50)},
                "orders": {"ord-a": make_order("ord-a", 5000, refunded_cents=150)},
                "batchItemFailures": [
                    {"itemIdentifier": "m-fail-create"},
                    {"itemIdentifier": "m-fail-cancel"},
                ],
            },
        )
        self.assertFalse(store.is_event_claimed("e-fail-create"))
        self.assertFalse(store.is_event_claimed("e-fail-cancel"))
        self.assertIsNone(store.get_refund("rf-fail"))
        self.assertEqual(store.get_refund("rf-cancel")["status"], "pending")
        self.assertEqual(store.get_order("ord-a")["refunded_cents"], 150)
        self.assertEqual(store.get_order("ord-b")["refunded_cents"], 300)

        retry = handler(
            {
                "Records": [
                    create_record("m-fail-create", "e-fail-create", "rf-fail", "ord-a", 200),
                    cancel_record("m-fail-cancel", "e-fail-cancel", "rf-cancel", "ord-b", 300),
                ]
            },
            context_for(store),
        )
        self.assertEqual(
            retry,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 0,
                "refunds": {
                    "rf-fail": refund_snapshot("rf-fail", "ord-a", 200),
                    "rf-cancel": refund_snapshot("rf-cancel", "ord-b", 300, status="cancelled"),
                },
                "orders": {
                    "ord-a": make_order("ord-a", 5000, refunded_cents=350),
                    "ord-b": make_order("ord-b", 5000, refunded_cents=0),
                },
                "batchItemFailures": [],
            },
        )

    def test_default_store_is_used_when_context_is_absent(self) -> None:
        suffix = uuid.uuid4().hex[:12]
        order_id = f"ord-default-{suffix}"
        refund_id = f"rf-default-{suffix}"
        event_ids = (f"e-default-create-{suffix}", f"e-default-confirm-{suffix}")
        default_store = refunds.get_default_store()
        default_store.seed_order(make_order(order_id, 2000))
        records = [
            create_record("m-default-1", event_ids[0], refund_id, order_id, 1200),
            confirm_record("m-default-2", event_ids[1], refund_id, order_id, 1200),
        ]
        first = handler({"Records": records})
        self.assertEqual(
            first,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 0,
                "refunds": {refund_id: refund_snapshot(refund_id, order_id, 1200, status="confirmed")},
                "orders": {order_id: make_order(order_id, 2000, refunded_cents=1200)},
                "batchItemFailures": [],
            },
        )
        second = handler({"Records": records})
        self.assertEqual(
            second,
            {
                "processed": 0,
                "duplicates": 2,
                "failed": 0,
                "refunds": {refund_id: refund_snapshot(refund_id, order_id, 1200, status="confirmed")},
                "orders": {order_id: make_order(order_id, 2000, refunded_cents=1200)},
                "batchItemFailures": [],
            },
        )

    def test_top_level_validation_whitespace_ids_and_extra_fields(self) -> None:
        store = VerifierStore()
        with self.assertRaises(ValueError):
            handler("not-a-dict", context_for(store))
        with self.assertRaises(ValueError):
            handler({"Records": "not-a-list"}, context_for(store))

        empty = handler({}, context_for(store))
        self.assertEqual(
            empty,
            {
                "processed": 0,
                "duplicates": 0,
                "failed": 0,
                "refunds": {},
                "orders": {},
                "batchItemFailures": [],
            },
        )

        store.seed_order(make_order("ord-ws", 1000))
        create_body = valid_body(
            "  e-ws  ",
            "  rf-ws  ",
            "  ord-ws  ",
            100,
            "CNY",
            "create",
            note="synthetic extra field",
        )
        create = make_record("  m-ws  ", create_body)
        create["attributes"] = {"source": "test"}
        confirm = confirm_record("m-ws-confirm", "e-ws-confirm", "rf-ws", "ord-ws", 100)
        records = [create, confirm, make_record("  m-bad-ws  ", "{bad")]
        result = handler({"Records": records, "extraTopLevel": True}, context_for(store))
        self.assertEqual(
            result,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 1,
                "refunds": {"rf-ws": refund_snapshot("rf-ws", "ord-ws", 100, status="confirmed")},
                "orders": {"ord-ws": make_order("ord-ws", 1000, refunded_cents=100)},
                "batchItemFailures": [{"itemIdentifier": "  m-bad-ws  "}],
            },
        )
        self.assertEqual(store.get_order("ord-ws")["refunded_cents"], 100)
        self.assertEqual(store.get_refund("rf-ws")["status"], "confirmed")

    def test_randomized_mixed_batches_match_independent_oracle(self) -> None:
        rng = random.Random(20261229)
        orders = [
            make_order("ord-rand-a", 12000, "CNY", "paid"),
            make_order("ord-rand-b", 8000, "USD", "paid"),
            make_order("ord-rand-c", 5000, "CNY", "closed"),
            make_order("ord-rand-d", 5000, "CNY", "unpaid"),
        ]
        refunds: dict[str, dict[str, Any]] = {}
        refund_ids: list[str] = []
        seen_events: list[str] = []
        batches: list[list[dict[str, Any]]] = [[], []]

        for index in range(160):
            target = batches[0] if index < 90 else batches[1]
            message_id = f"msg-rand-{index:03d}"
            event_id = f"evt-rand-{index:03d}"
            roll = rng.random()

            if roll < 0.08:
                target.append(make_record(message_id, "{broken-json"))
                continue
            if roll < 0.14:
                target.append(make_record(message_id, "[1, 2, 3]"))
                continue
            if roll < 0.22:
                if rng.random() < 0.5:
                    body = valid_body(event_id, f"rf-bad-{index}", "ord-rand-a", 100, "CNY", "create")
                    field = rng.choice(["event_id", "refund_id", "order_id", "amount_cents", "currency", "action"])
                    body.pop(field, None)
                    if field != "event_id":
                        seen_events.append(event_id)
                    target.append(make_record(message_id, body))
                else:
                    seen_events.append(event_id)
                    target.append(
                        make_record(
                            message_id,
                            valid_body(
                                event_id,
                                f"rf-bad-{index}",
                                "ord-rand-a",
                                100,
                                "CNY",
                                rng.choice(["refund", "CREATE", "cancel "]),
                            ),
                        )
                    )
                continue
            if roll < 0.30:
                seen_events.append(event_id)
                target.append(
                    make_record(
                        message_id,
                        valid_body(
                            event_id,
                            f"rf-bad-{index}",
                            rng.choice(orders)["order_id"],
                            rng.choice([0, -7, 2.5, True, "100", None]),
                            "CNY",
                            "create",
                        ),
                    )
                )
                continue
            if roll < 0.36:
                seen_events.append(event_id)
                target.append(
                    make_record(
                        message_id,
                        valid_body(
                            event_id,
                            f"rf-bad-{index}",
                            "ord-rand-a",
                            100,
                            rng.choice(["cny", "USDT", "CNY ", 123]),
                            "create",
                        ),
                    )
                )
                continue
            if roll < 0.41:
                if rng.random() < 0.5:
                    seen_events.append(event_id)
                    target.append(
                        make_record(
                            None,
                            valid_body(event_id, f"rf-bad-{index}", "ord-rand-a", 100),
                        )
                    )
                else:
                    target.append("not-a-record")
                continue
            if roll < 0.47 and seen_events:
                reused_event = rng.choice(seen_events)
                if refund_ids and rng.random() < 0.7:
                    refund_id = rng.choice(refund_ids)
                    spec = refunds[refund_id]
                    target.append(
                        make_record(
                            message_id,
                            valid_body(
                                reused_event,
                                refund_id,
                                spec["order_id"],
                                spec["amount_cents"],
                                spec["currency"],
                                rng.choice(["create", "confirm", "cancel"]),
                            ),
                        )
                    )
                else:
                    target.append(make_record(message_id, valid_body(reused_event, f"rf-dup-{index}", "ord-rand-a", 100)))
                continue

            # A valid new event: mostly creates, plus matching and mismatched
            # confirm/cancel operations against refunds that were attempted.
            seen_events.append(event_id)
            if refund_ids and rng.random() < 0.42:
                action = rng.choice(["confirm", "cancel"])
                refund_id = rng.choice(refund_ids)
                spec = refunds[refund_id]
                order_id = spec["order_id"]
                amount = spec["amount_cents"]
                currency = spec["currency"]
                if rng.random() < 0.18:
                    mutation = rng.choice(["amount", "order", "currency"])
                    if mutation == "amount":
                        amount += rng.randint(1, 500)
                    elif mutation == "order":
                        order_id = rng.choice(orders)["order_id"]
                    else:
                        currency = "USD" if currency == "CNY" else "CNY"
                target.append(make_record(message_id, valid_body(event_id, refund_id, order_id, amount, currency, action)))
            else:
                if refund_ids and rng.random() < 0.2:
                    refund_id = rng.choice(refund_ids)
                    spec = refunds[refund_id]
                    order_id = spec["order_id"]
                    amount = spec["amount_cents"]
                    currency = spec["currency"]
                else:
                    refund_id = f"rf-rand-{index:03d}"
                    chosen_order = rng.choice(orders)
                    order_id = chosen_order["order_id"]
                    currency = chosen_order["currency"] if rng.random() < 0.85 else rng.choice(["CNY", "USD"])
                    amount = rng.choice([rng.randint(50, 2500), rng.randint(100, 7000)])
                    if refund_id not in refunds:
                        refunds[refund_id] = {
                            "order_id": order_id,
                            "amount_cents": amount,
                            "currency": currency,
                        }
                        refund_ids.append(refund_id)
                target.append(make_record(message_id, valid_body(event_id, refund_id, order_id, amount, currency, "create")))

        handler_store = VerifierStore()
        oracle_store = VerifierStore()
        for seed_order in orders:
            handler_store.seed_order(seed_order)
            oracle_store.seed_order(seed_order)

        totals = {"processed": 0, "duplicates": 0, "failed": 0}
        for batch in batches:
            actual = handler({"Records": batch}, context_for(handler_store))
            expected = oracle_batch(batch, oracle_store)
            self.assertEqual(actual, expected)
            for key in totals:
                totals[key] += actual[key]

        self.assertGreater(totals["processed"], 0)
        self.assertGreater(totals["duplicates"], 0)
        self.assertGreater(totals["failed"], 0)
        self.assertEqual(handler_store.claimed_event_ids(), oracle_store.claimed_event_ids())
        self.assertEqual(handler_store.order_ids(), oracle_store.order_ids())
        self.assertEqual(handler_store.refund_ids(), oracle_store.refund_ids())
        for order_id in handler_store.order_ids():
            self.assertEqual(handler_store.get_order(order_id), oracle_store.get_order(order_id))
        for refund_id in handler_store.refund_ids():
            self.assertEqual(handler_store.get_refund(refund_id), oracle_store.get_refund(refund_id))


if __name__ == "__main__":
    unittest.main()
