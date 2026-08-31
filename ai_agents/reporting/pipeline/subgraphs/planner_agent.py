"""
PlannerAgent subgraph — generates a step-by-step SQL execution plan and
fills in schema gaps identified during planning.

Flow:
  draft_plan → identify_gaps → retrieve_gap_schema
                 ↓ (no gaps or max iterations)
                END

Uses Sonnet for planning (complex reasoning) and Haiku for gap identification.
"""
import logging
from typing import Literal

from langchain_core.messages import SystemMessage, HumanMessage
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from langgraph.graph import StateGraph, START, END
from pydantic import BaseModel

from ai_agents.reporting.schema.retriever import retrieve_targeted_schema
from ..state import PlannerAgentState

logger = logging.getLogger(__name__)

_MAX_ITERATIONS = 1  # One gap-fill pass is enough


# ── Pydantic schemas ──────────────────────────────────────────────────────────

class GapAnalysis(BaseModel):
    has_gaps: bool
    missing_tables: list[str]   # Exact Django db_table names
    reasoning: str


# ── Prompts ───────────────────────────────────────────────────────────────────

_PLAN_SYSTEM = """
You are a senior SQL analyst for a project management SaaS.
Given a business analytics question and the database schema below, write a
concise step-by-step plan for constructing the SQL query.

Your plan must:
1. Identify the primary table(s) to query
2. List any JOINs required and the FK columns to use
3. Specify the aggregation (SUM, COUNT, AVG, etc.) and GROUP BY columns
4. Specify any WHERE / HAVING filters (including date range if applicable)
5. Note the expected output columns

Format: numbered list, one sentence per step.
Write ONLY the plan — no SQL yet.
"""

_GAP_SYSTEM = """
You are reviewing a SQL execution plan.
Given the plan and the database schema provided, check if any table or column
referenced in the plan is MISSING from the schema context.

Return:
- has_gaps: true if any table/column referenced in the plan is missing from schema
- missing_tables: list of Django db_table names that need to be fetched
- reasoning: one sentence

Be conservative — only flag tables that are clearly referenced in the plan
but absent from the schema context.
"""


# ── Node functions ────────────────────────────────────────────────────────────

def draft_plan_node(state: PlannerAgentState) -> dict:
    question = state["question"]
    schema_chars = len(state.get("schema_context", ""))
    logger.debug("[planner:draft] START | question=%r schema_chars=%d", question[:120], schema_chars)
    prompt = (
        f"Question: {question}\n\n"
        f"Database Schema:\n{state['schema_context']}"
    )
    try:
        response = invoke_with_trace(
            get_llm(fast=False),
            [
                SystemMessage(content=_PLAN_SYSTEM),
                HumanMessage(content=prompt),
            ],
            operation_name="nl_draft_plan",
            agent_name="nl_reporting",
            phase="llm",
            fast=False,
        )
        plan = response.content.strip()
        logger.info(
            "[planner:draft] OK | plan_chars=%d plan_preview=%r",
            len(plan), plan[:100].replace("\n", " "),
        )
        return {"sql_plan": plan, "plan_iterations": 0}
    except Exception as exc:
        logger.error("[planner:draft] FAIL | error=%s", exc, exc_info=True)
        return {"sql_plan": f"Query: {question}", "plan_iterations": 0}


def identify_gaps_node(state: PlannerAgentState) -> dict:
    iterations = state.get("plan_iterations", 0) + 1

    if iterations > _MAX_ITERATIONS:
        logger.debug("[planner:gaps] skipping — max_iterations=%d reached", _MAX_ITERATIONS)
        return {"plan_iterations": iterations, "gaps": []}

    logger.debug("[planner:gaps] START | iteration=%d", iterations)
    prompt = (
        f"Plan:\n{state['sql_plan']}\n\n"
        f"Schema context available:\n{state['schema_context'][:8000]}"
    )
    try:
        structured = get_llm(fast=True).with_structured_output(GapAnalysis)
        analysis: GapAnalysis = invoke_with_trace(
            structured,
            [
                SystemMessage(content=_GAP_SYSTEM),
                HumanMessage(content=prompt),
            ],
            operation_name="nl_identify_gaps",
            agent_name="nl_reporting",
            phase="llm",
            fast=True,
        )
        gaps = analysis.missing_tables if analysis.has_gaps else []
        logger.info(
            "[planner:gaps] OK | has_gaps=%s gaps=%s reasoning=%r",
            analysis.has_gaps, gaps, analysis.reasoning,
        )
        return {"plan_iterations": iterations, "gaps": gaps}
    except Exception as exc:
        logger.error("[planner:gaps] FAIL | error=%s", exc, exc_info=True)
        return {"plan_iterations": iterations, "gaps": []}


def retrieve_gap_schema_node(state: PlannerAgentState) -> dict:
    gaps = state.get("gaps", [])
    if not gaps:
        return {}

    logger.info("[planner:gap_fill] fetching missing tables=%s", gaps)
    gap_context = retrieve_targeted_schema(gaps)
    if not gap_context:
        logger.warning("[planner:gap_fill] no schema found for tables=%s", gaps)
        return {}

    merged = state["schema_context"] + "\n\n---\n\n" + gap_context
    logger.info("[planner:gap_fill] OK | added_chars=%d", len(gap_context))
    return {"schema_context": merged, "gap_schema": gap_context}


def _route_gaps(state: PlannerAgentState) -> Literal["retrieve_gap_schema", "__end__"]:
    if state.get("gaps"):
        logger.debug("[planner:route] has_gaps → retrieve_gap_schema")
        return "retrieve_gap_schema"
    logger.debug("[planner:route] no_gaps → END")
    return END


# ── Build and compile ─────────────────────────────────────────────────────────

def build_planner_agent() -> "CompiledGraph":  # noqa: F821
    graph = StateGraph(PlannerAgentState)

    graph.add_node("draft_plan", draft_plan_node)
    graph.add_node("identify_gaps", identify_gaps_node)
    graph.add_node("retrieve_gap_schema", retrieve_gap_schema_node)

    graph.add_edge(START, "draft_plan")
    graph.add_edge("draft_plan", "identify_gaps")
    graph.add_conditional_edges(
        "identify_gaps",
        _route_gaps,
        ["retrieve_gap_schema", END],
    )
    graph.add_edge("retrieve_gap_schema", END)

    return graph.compile()


planner_agent = build_planner_agent()
