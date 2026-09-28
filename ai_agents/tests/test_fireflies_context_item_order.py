"""
Tests for Fireflies context extracted-item ordering (#1481).
"""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.test import SimpleTestCase

from ai_agents.services.fireflies_context_injection_service import (
    FirefliesContextInjectionService,
)
from ai_agents.services.fireflies_context_item_order import (
    effective_timestamp_seconds,
    parse_display_timestamp,
    sort_extracted_items_newest_first,
)


class ParseTimestampTests(SimpleTestCase):
    def test_parse_display_timestamp_mm_ss(self):
        self.assertEqual(parse_display_timestamp("21:03"), 21 * 60 + 3)

    def test_parse_display_timestamp_hms(self):
        self.assertEqual(parse_display_timestamp("1:05:07"), 3600 + 5 * 60 + 7)


class SortExtractedItemsTests(SimpleTestCase):
    def test_newest_first_by_seconds(self):
        items = [
            {"item_id": "a", "timestamp_seconds": 100},
            {"item_id": "b", "timestamp_seconds": 500},
            {"item_id": "c", "timestamp_seconds": 300},
        ]
        ordered = sort_extracted_items_newest_first(items)
        self.assertEqual(
            [i["item_id"] for i in ordered],
            ["b", "c", "a"],
        )

    def test_null_timestamp_seconds_sort_last(self):
        items = [
            {"item_id": "known", "timestamp_seconds": 200},
            {"item_id": "unknown", "timestamp_seconds": None, "timestamp": ""},
            {"item_id": "later", "timestamp_seconds": 400},
        ]
        ordered = sort_extracted_items_newest_first(items)
        self.assertEqual(
            [i["item_id"] for i in ordered],
            ["later", "known", "unknown"],
        )

    def test_same_timestamp_seconds_sort_by_item_id(self):
        items = [
            {"item_id": "item-z", "timestamp_seconds": 100},
            {"item_id": "item-a", "timestamp_seconds": 100},
            {"item_id": "item-m", "timestamp_seconds": 100},
        ]
        ordered = sort_extracted_items_newest_first(items)
        self.assertEqual(
            [i["item_id"] for i in ordered],
            ["item-a", "item-m", "item-z"],
        )

    def test_sort_is_deterministic(self):
        items = [
            {"item_id": "b", "timestamp": "5:37"},
            {"item_id": "a", "timestamp": "21:03"},
        ]
        first = sort_extracted_items_newest_first(items)
        second = sort_extracted_items_newest_first(list(reversed(items)))
        self.assertEqual(
            [i["item_id"] for i in first],
            [i["item_id"] for i in second],
        )

    def test_effective_seconds_parses_timestamp_fallback(self):
        item = {"timestamp_seconds": None, "timestamp": "14:40"}
        self.assertEqual(effective_timestamp_seconds(item), 14 * 60 + 40)


class GroupItemsBucketOrderTests(SimpleTestCase):
    def test_each_bucket_newest_first_bucket_order_unchanged(self):
        injection = SimpleNamespace(
            extracted_items=[
                {
                    "item_id": "ct-old",
                    "timestamp_seconds": 100,
                    "routing_group": "current_target",
                },
                {
                    "item_id": "ct-new",
                    "timestamp_seconds": 900,
                    "routing_group": "current_target",
                },
                {
                    "item_id": "sib-new",
                    "timestamp_seconds": 800,
                    "routing_group": "sibling",
                },
                {
                    "item_id": "un-old",
                    "timestamp_seconds": 50,
                    "routing_group": "unmatched",
                },
                {
                    "item_id": "un-new",
                    "timestamp_seconds": 1200,
                    "routing_group": "unmatched",
                },
            ],
        )
        grouped = FirefliesContextInjectionService._group_items(injection)
        self.assertEqual(
            [g["routing_group"] for g in grouped],
            ["current_target", "sibling", "unmatched"],
        )
        self.assertEqual(
            [i["item_id"] for i in grouped[0]["items"]],
            ["ct-new", "ct-old"],
        )
        self.assertEqual(
            [i["item_id"] for i in grouped[1]["items"]],
            ["sib-new"],
        )
        self.assertEqual(
            [i["item_id"] for i in grouped[2]["items"]],
            ["un-new", "un-old"],
        )
