"""Basic regression tests for the normal create -> confirm flow.

These tests pass in the initial workspace and must keep passing after the fix.
They intentionally do not cover duplicates, illegal transitions, over-refunds,
or malformed records; the independent verifier covers those behaviours.
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from refunds import MemoryStore, get_default_store, handler


def record(message_id: str, **body: object) -> dict:
    return {"messageId": message_id, "body": json.dumps(body)}


def body(
    event_id: str,
    refund_id: str,
    order_id: str,
    amount_cents: int,
    action: str = "create",
) -> dict:
    return {
        "event_id": event_id,
        "refund_id": refund_id,
        "order_id": order_id,
        "amount_cents": amount_cents,
        "currency": "CNY",
        "action": action,
    }


def order(order_id: str, paid_cents: int) -> dict:
    return {
        "order_id": order_id,
        "paid_cents": paid_cents,
        "refunded_cents": 0,
        "currency": "CNY",
        "status": "paid",
    }


class BasicHandlerTests(unittest.TestCase):
    def test_empty_batch_returns_zeroes(self) -> None:
        store = MemoryStore()
        result = handler({"Records": []}, SimpleNamespace(store=store))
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

    def test_create_then_confirm_on_injected_store(self) -> None:
        store = MemoryStore()
        store.seed_order(order("ord-basic-1", 5000))
        batch = {
            "Records": [
                record(
                    "msg-basic-1",
                    **body("evt-basic-1", "rf-basic-1", "ord-basic-1", 1200),
                ),
                record(
                    "msg-basic-2",
                    **body("evt-basic-2", "rf-basic-1", "ord-basic-1", 1200, "confirm"),
                ),
            ]
        }
        result = handler(batch, SimpleNamespace(store=store))
        self.assertEqual(
            result,
            {
                "processed": 2,
                "duplicates": 0,
                "failed": 0,
                "refunds": {
                    "rf-basic-1": {
                        "refund_id": "rf-basic-1",
                        "order_id": "ord-basic-1",
                        "amount_cents": 1200,
                        "currency": "CNY",
                        "status": "confirmed",
                    }
                },
                "orders": {
                    "ord-basic-1": {
                        "order_id": "ord-basic-1",
                        "paid_cents": 5000,
                        "refunded_cents": 1200,
                        "currency": "CNY",
                        "status": "paid",
                    }
                },
                "batchItemFailures": [],
            },
        )
        self.assertEqual(store.get_order("ord-basic-1")["refunded_cents"], 1200)
        self.assertEqual(store.get_refund("rf-basic-1")["status"], "confirmed")

    def test_two_orders_are_independent(self) -> None:
        store = MemoryStore()
        store.seed_order(order("ord-basic-2", 3000))
        store.seed_order(order("ord-basic-3", 4000))
        batch = {
            "Records": [
                record(
                    "msg-basic-3",
                    **body("evt-basic-3", "rf-basic-2", "ord-basic-2", 500),
                ),
                record(
                    "msg-basic-4",
                    **body("evt-basic-4", "rf-basic-2", "ord-basic-2", 500, "confirm"),
                ),
                record(
                    "msg-basic-5",
                    **body("evt-basic-5", "rf-basic-3", "ord-basic-3", 900),
                ),
                record(
                    "msg-basic-6",
                    **body("evt-basic-6", "rf-basic-3", "ord-basic-3", 900, "confirm"),
                ),
            ]
        }
        result = handler(batch, SimpleNamespace(store=store))
        self.assertEqual(result["processed"], 4)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["orders"]["ord-basic-2"]["refunded_cents"], 500)
        self.assertEqual(result["orders"]["ord-basic-3"]["refunded_cents"], 900)
        self.assertEqual(result["refunds"]["rf-basic-2"]["status"], "confirmed")
        self.assertEqual(result["refunds"]["rf-basic-3"]["status"], "confirmed")

    def test_default_store_is_used_when_context_is_absent(self) -> None:
        store = get_default_store()
        store.seed_order(order("ord-basic-default", 2000))
        batch = {
            "Records": [
                record(
                    "msg-basic-7",
                    **body("evt-basic-7", "rf-basic-default", "ord-basic-default", 700),
                ),
                record(
                    "msg-basic-8",
                    **body("evt-basic-8", "rf-basic-default", "ord-basic-default", 700, "confirm"),
                ),
            ]
        }
        result = handler(batch)
        self.assertEqual(result["processed"], 2)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["orders"]["ord-basic-default"]["refunded_cents"], 700)
        self.assertEqual(result["refunds"]["rf-basic-default"]["status"], "confirmed")


if __name__ == "__main__":
    unittest.main()
