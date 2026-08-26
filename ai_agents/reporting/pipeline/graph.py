"""
Outer NLReportingGraph — orchestrates the full NL-to-SQL reporting pipeline.

Node sequence:
  run_schema_agent → generate_cot → validate
       ↑ (repair loop via route_after_validate)
  repair ←────────── validate (if error)
       ↓ (validated)
  dry_run → route_after_dry_run → execute → format → END
                      ↓ (EXPLAIN failed — try to repair once more)
                    repair

generate_cot replaces the old draft_plan → generate two-step sequence with a
single chain-of-thought call that reasons then writes SQL — saves one full
expensive-model call per request.

The PlannerAgent subgraph is no longer wired into the graph; schema gap-filling
is handled entirely by SchemaAgent's completeness check loop.
"""
import logging
from typing import Literal

from langgraph.graph import StateGraph, START, END

from .state import NLReportingState, SchemaAgentState
from .subgraphs.schema_agent import schema_agent
from .nodes.generate_cot_node import generate_cot_node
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
    from ai_agents.observability.metadata import langchain_run_config

    run_config = langchain_run_config(
        run_name="nl_schema_agent_invoke",
        operation_name="nl_schema_agent",
        agent_name="nl_reporting",
        session_id="none",
        user_id="system",
    )
    result = schema_agent.invoke(subgraph_input, config=run_config)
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

    # Schema retrieval subgraph adapter
    graph.add_node("run_schema_agent", run_schema_agent)

    # SQL pipeline nodes
    graph.add_node("generate_cot", generate_cot_node)
    graph.add_node("validate", validate_node)
    graph.add_node("repair", repair_node)
    graph.add_node("dry_run", dry_run_node)
    graph.add_node("execute", execute_node)
    graph.add_node("format", format_node)

    # Edges: schema → generate_cot (replaces schema → planner → generate)
    graph.add_edge(START, "run_schema_agent")
    graph.add_edge("run_schema_agent", "generate_cot")
    graph.add_edge("generate_cot", "validate")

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
