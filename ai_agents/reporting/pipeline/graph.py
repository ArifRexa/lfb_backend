"""
Outer NLReportingGraph — orchestrates the full NL-to-SQL reporting pipeline.

Node sequence:
  run_schema_agent → run_planner_agent → generate → validate
       ↑ (repair loop via route_after_validate)
  repair ←───────── validate (if error)
       ↓ (validated)
  dry_run → route_after_dry_run → execute → format → END
                      ↓ (EXPLAIN failed — try to repair once more)
                    repair

Subgraph adapter nodes translate between the outer NLReportingState and the
subgraph-specific state types (SchemaAgentState, PlannerAgentState).
"""
import logging
from typing import Literal

from langgraph.graph import StateGraph, START, END

from .state import NLReportingState, SchemaAgentState, PlannerAgentState
from .subgraphs.schema_agent import schema_agent
from .subgraphs.planner_agent import planner_agent
from .nodes.generate_node import generate_node
from .nodes.validate_node import validate_node
from .nodes.repair_node import repair_node
from .nodes.dry_run_node import dry_run_node
from .nodes.execute_node import execute_node
from .nodes.format_node import format_node

logger = logging.getLogger(__name__)

_MAX_REPAIRS = 3


# ── Subgraph adapter nodes ────────────────────────────────────────────────────

def run_schema_agent(state: NLReportingState) -> dict:
    """Invoke SchemaAgent subgraph and merge results into outer state."""
    question = state["question"]
    logger.info("[schema_agent] START | question=%r", question[:120] if question else "")
    subgraph_input: SchemaAgentState = {
        "question": question,
        "sub_queries": [],
        "retrieved_tables": [],
        "expanded_tables": [],
        "schema_context": "",
        "schema_complete": False,
        "schema_iterations": 0,
        "extra_tables": [],
    }
    result = schema_agent.invoke(subgraph_input)
    tables = result.get("retrieved_tables", [])
    ctx = result.get("schema_context", "")
    logger.info(
        "[schema_agent] OK | tables_retrieved=%d schema_chars=%d tables=%s",
        len(tables), len(ctx), tables,
    )
    return {
        "sub_queries": result.get("sub_queries", []),
        "retrieved_tables": tables,
        "expanded_tables": result.get("expanded_tables", []),
        "schema_context": ctx,
        "pipeline_stage": "schema_agent",
    }


def run_planner_agent(state: NLReportingState) -> dict:
    """Invoke PlannerAgent subgraph and merge results into outer state."""
    question = state["question"]
    schema_chars = len(state.get("schema_context", ""))
    logger.info("[planner_agent] START | question=%r schema_chars=%d", question[:120] if question else "", schema_chars)
    subgraph_input: PlannerAgentState = {
        "question": question,
        "schema_context": state.get("schema_context", ""),
        "sql_plan": "",
        "gaps": [],
        "gap_schema": "",
        "plan_iterations": 0,
    }
    result = planner_agent.invoke(subgraph_input)
    plan = result.get("sql_plan", "")
    logger.info("[planner_agent] OK | plan_chars=%d plan_preview=%r", len(plan), plan[:100].replace("\n", " "))
    return {
        "sql_plan": plan,
        "schema_context": result.get("schema_context", state.get("schema_context", "")),
        "pipeline_stage": "planner_agent",
    }


# ── Routing functions ─────────────────────────────────────────────────────────

def route_after_validate(
    state: NLReportingState,
) -> Literal["repair", "dry_run", "format"]:
    attempts = state.get("repair_attempts", 0)
    if state.get("error"):
        logger.warning("[route] validate→format | unrecoverable error=%r", state["error"])
        return "format"
    if state.get("validation_error"):
        if attempts >= _MAX_REPAIRS:
            logger.error(
                "[route] validate→format | max_repairs=%d exhausted error=%r",
                _MAX_REPAIRS, state.get("validation_error"),
            )
            return "format"
        logger.info(
            "[route] validate→repair | attempt=%d/%d error=%r",
            attempts + 1, _MAX_REPAIRS, state.get("validation_error"),
        )
        return "repair"
    logger.debug("[route] validate→dry_run")
    return "dry_run"


def route_after_dry_run(
    state: NLReportingState,
) -> Literal["repair", "execute", "format"]:
    attempts = state.get("repair_attempts", 0)
    if state.get("error"):
        logger.warning("[route] dry_run→format | unrecoverable error=%r", state["error"])
        return "format"
    if state.get("validation_error"):
        if attempts >= _MAX_REPAIRS:
            logger.error(
                "[route] dry_run→format | max_repairs=%d exhausted explain_error=%r",
                _MAX_REPAIRS, state.get("validation_error"),
            )
            return "format"
        logger.info(
            "[route] dry_run→repair | attempt=%d/%d explain_error=%r",
            attempts + 1, _MAX_REPAIRS, state.get("validation_error"),
        )
        return "repair"
    logger.debug("[route] dry_run→execute")
    return "execute"


# ── Build and compile ─────────────────────────────────────────────────────────

def build_nl_reporting_graph():
    graph = StateGraph(NLReportingState)

    # Adapter nodes for subgraphs
    graph.add_node("run_schema_agent", run_schema_agent)
    graph.add_node("run_planner_agent", run_planner_agent)

    # SQL pipeline nodes
    graph.add_node("generate", generate_node)
    graph.add_node("validate", validate_node)
    graph.add_node("repair", repair_node)
    graph.add_node("dry_run", dry_run_node)
    graph.add_node("execute", execute_node)
    graph.add_node("format", format_node)

    # Edges
    graph.add_edge(START, "run_schema_agent")
    graph.add_edge("run_schema_agent", "run_planner_agent")
    graph.add_edge("run_planner_agent", "generate")
    graph.add_edge("generate", "validate")

    graph.add_conditional_edges(
        "validate",
        route_after_validate,
        ["repair", "dry_run", "format"],
    )

    # After repair, always re-validate
    graph.add_edge("repair", "validate")

    graph.add_conditional_edges(
        "dry_run",
        route_after_dry_run,
        ["repair", "execute", "format"],
    )

    graph.add_edge("execute", "format")
    graph.add_edge("format", END)

    return graph.compile()


nl_reporting_graph = build_nl_reporting_graph()
