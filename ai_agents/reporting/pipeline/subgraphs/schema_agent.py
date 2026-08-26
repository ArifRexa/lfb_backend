"""
SchemaAgent subgraph — agentic schema retrieval with iterative gap-filling.

Flow:
  decompose → multi_hop_retrieve → check_schema_complete
                 ↑_______________________↓ (loop max 2x if incomplete)
                                         ↓ (complete)
                                        END

Haiku acts as the completeness judge in check_schema_complete.
"""
import logging
from typing import Literal

from langchain_core.messages import SystemMessage, HumanMessage
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from langgraph.graph import StateGraph, START, END
from pydantic import BaseModel

from ai_agents.reporting.schema.retriever import (
    decompose_question,
    retrieve_schema_for_question,
    retrieve_targeted_schema,
)
from ..state import SchemaAgentState

logger = logging.getLogger(__name__)

_MAX_ITERATIONS = 2


# ── Pydantic response schema for completeness check ──────────────────────────

class SchemaCompletenessJudgement(BaseModel):
    is_complete: bool
    missing_tables: list[str]   # Empty if complete; else table names to fetch
    reasoning: str              # One-line explanation


_JUDGE_SYSTEM = """
You are a SQL schema review assistant.
Given a business analytics question and the schema context retrieved so far,
decide whether the schema is sufficient to write a correct SQL query.

Answer with:
- is_complete: true if the schema covers all tables/columns needed
- missing_tables: list of table names that are needed but absent (use Django db_table names like "billing_bill")
- reasoning: one sentence

If is_complete is true, missing_tables must be empty.
"""


# ── Node functions ────────────────────────────────────────────────────────────

def decompose_node(state: SchemaAgentState) -> dict:
    question = state["question"]
    logger.debug("[schema_agent:decompose] START | question=%r", question[:120])
    sub_queries = decompose_question(question)
    logger.info("[schema_agent:decompose] OK | sub_queries=%d %s", len(sub_queries), sub_queries)
    return {"sub_queries": sub_queries, "schema_iterations": 0}


def multi_hop_retrieve_node(state: SchemaAgentState) -> dict:
    extra = state.get("extra_tables") or []
    logger.debug(
        "[schema_agent:retrieve] START | iteration=%d sub_queries=%s extra_tables=%s",
        state.get("schema_iterations", 0), state.get("sub_queries"), extra,
    )
    result = retrieve_schema_for_question(
        question=state["question"],
        sub_queries=state.get("sub_queries"),
        extra_tables=extra,
    )
    tables = result["retrieved_tables"]
    logger.info(
        "[schema_agent:retrieve] OK | tables=%s schema_chars=%d",
        tables, len(result["schema_context"]),
    )
    return {
        "schema_context": result["schema_context"],
        "retrieved_tables": tables,
        "expanded_tables": list(result["expanded_tables"]),
        "sub_queries": result["sub_queries"],
    }


def check_schema_complete_node(state: SchemaAgentState) -> dict:
    iterations = state.get("schema_iterations", 0) + 1

    if iterations >= _MAX_ITERATIONS:
        logger.info("[schema_agent:check] max_iterations=%d reached, marking complete", _MAX_ITERATIONS)
        return {"schema_complete": True, "schema_iterations": iterations}

    prompt = (
        f"Question: {state['question']}\n\n"
        f"Schema retrieved so far:\n{state['schema_context'][:8000]}"
    )
    try:
        # max_tokens=300: structured output — bool + list + sentence.
        # 300 (not 200) gives headroom for Anthropic's tool-call JSON wrapper (~80 token overhead).
        structured = get_llm(fast=True, max_tokens=300).with_structured_output(SchemaCompletenessJudgement)
        judgement: SchemaCompletenessJudgement = invoke_with_trace(
            structured,
            [
                SystemMessage(content=_JUDGE_SYSTEM),
                HumanMessage(content=prompt),
            ],
            operation_name="nl_schema_completeness",
            agent_name="nl_reporting",
            phase="llm",
            fast=True,
        )
        if judgement.is_complete or not judgement.missing_tables:
            logger.info(
                "[schema_agent:check] COMPLETE | iteration=%d reasoning=%r",
                iterations, judgement.reasoning,
            )
            return {"schema_complete": True, "schema_iterations": iterations}

        gap_context = retrieve_targeted_schema(judgement.missing_tables)
        merged = (
            state["schema_context"] + "\n\n---\n\n" + gap_context
            if gap_context else state["schema_context"]
        )
        logger.info(
            "[schema_agent:check] GAP_FILL | iteration=%d missing=%s reasoning=%r",
            iterations, judgement.missing_tables, judgement.reasoning,
        )
        return {
            "schema_complete": False,
            "schema_iterations": iterations,
            "schema_context": merged,
            "extra_tables": judgement.missing_tables,
        }

    except Exception as exc:
        logger.error(
            "[schema_agent:check] FAIL | forcing complete | error=%s",
            exc, exc_info=True,
        )
        return {"schema_complete": True, "schema_iterations": iterations}


def _route_completeness(state: SchemaAgentState) -> Literal["multi_hop_retrieve", "__end__"]:
    if state.get("schema_complete"):
        logger.debug("[schema_agent:route] complete → END")
        return END
    logger.debug("[schema_agent:route] incomplete → multi_hop_retrieve")
    return "multi_hop_retrieve"


# ── Build and compile ─────────────────────────────────────────────────────────

def build_schema_agent() -> "CompiledGraph":  # noqa: F821
    graph = StateGraph(SchemaAgentState)

    graph.add_node("decompose", decompose_node)
    graph.add_node("multi_hop_retrieve", multi_hop_retrieve_node)
    graph.add_node("check_schema_complete", check_schema_complete_node)

    graph.add_edge(START, "decompose")
    graph.add_edge("decompose", "multi_hop_retrieve")
    graph.add_edge("multi_hop_retrieve", "check_schema_complete")
    graph.add_conditional_edges(
        "check_schema_complete",
        _route_completeness,
        ["multi_hop_retrieve", END],
    )

    return graph.compile()


schema_agent = build_schema_agent()
