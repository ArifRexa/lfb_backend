"""Tests for LangSmith observability module."""

from django.test import TestCase, override_settings

from ai_agents.observability.config import configure_langsmith
from ai_agents.observability.metadata import build_trace_metadata, langchain_run_config
from ai_agents.observability.openai_client import get_openai_client, reset_openai_client_cache
from ai_agents.observability.pricing import (
    cache_avoided_for_operation,
    estimate_cost,
    get_model_pricing,
)
from ai_agents.observability.redaction import redact_value
from ai_agents.observability.traceable import tag_cache_hit


class LangSmithObservabilityTests(TestCase):
    def test_build_trace_metadata_requires_operation_and_agent(self):
        with self.assertRaises(ValueError):
            build_trace_metadata(operation_name="", agent_name="x", provider="openai", model="gpt-4o-mini")

    def test_build_trace_metadata_populates_defaults(self):
        meta = build_trace_metadata(
            operation_name="test_op",
            agent_name="test_agent",
            provider="openai",
            model="gpt-4o-mini",
        )
        self.assertEqual(meta["operation_name"], "test_op")
        self.assertEqual(meta["agent_name"], "test_agent")
        self.assertEqual(meta["provider"], "openai")
        self.assertEqual(meta["model"], "gpt-4o-mini")
        self.assertIn("session_id", meta)
        self.assertIn("user_id", meta)

    def test_langchain_run_config_has_tags(self):
        cfg = langchain_run_config(
            run_name="test_run",
            operation_name="test_op",
            agent_name="test_agent",
            provider="openai",
            model="gpt-4o-mini",
        )
        self.assertEqual(cfg["run_name"], "test_run")
        self.assertIn("agent:test_agent", cfg["tags"])

    @override_settings(LANGSMITH_TRACING=False, OPENAI_API_KEY="sk-test")
    def test_openai_client_plain_when_tracing_disabled(self):
        reset_openai_client_cache()
        client = get_openai_client()
        self.assertIsNotNone(client)

    @override_settings(LANGSMITH_TRACING=True, LANGSMITH_API_KEY="", OPENAI_API_KEY="sk-test")
    def test_configure_langsmith_disabled_without_api_key(self):
        reset_openai_client_cache()
        enabled = configure_langsmith()
        self.assertFalse(enabled)

    def test_pricing_estimate_known_model(self):
        cost = estimate_cost("openai", "gpt-4o-mini", input_tokens=1000, output_tokens=500)
        self.assertIsNotNone(cost)
        self.assertGreater(cost, 0)

    def test_pricing_unknown_model_returns_none(self):
        self.assertIsNone(get_model_pricing("unknown-model-xyz"))

    def test_cache_avoided_for_operation(self):
        avoided = cache_avoided_for_operation("bravo_route_llm", "gpt-4o-mini", provider="openai")
        self.assertIsNotNone(avoided)
        self.assertGreater(avoided, 0)

    def test_redact_base64_image(self):
        blob = "data:image/png;base64," + ("A" * 200)
        out = redact_value(blob)
        self.assertIn("REDACTED", out)

    def test_tag_cache_hit_does_not_raise(self):
        tag_cache_hit("bravo_route_llm", "gpt-4o-mini", provider="openai")
