"""
LangGraph state schemas for the NL Reporting pipeline.

Three scoped state types:
  - SchemaAgentState  — decompose → multi-hop retrieval loop
  - PlannerAgentState — draft plan → gap-fill loop
  - NLReportingState  — outer graph that orchestrates both subgraphs + SQL pipeline
"""
from typing import Any
from typing_extensions import TypedDict, Annotated
import operator


class SchemaAgentState(TypedDict):
    question: str
    sub_queries: list[str]              # Haiku-generated targeted sub-queries
    retrieved_tables: list[str]         # Tables from search (pre-expansion)
    expanded_tables: list[str]          # Tables including FK neighbors
    schema_context: str                 # Concatenated table docs for LLM
    schema_complete: bool               # Judge verdict: schema sufficient?
    schema_iterations: int              # Loop guard (max 2)
    extra_tables: list[str]             # Gap-fill tables injected between iterations


class PlannerAgentState(TypedDict):
    question: str
    schema_context: str
    sql_plan: str                       # Step-by-step natural language plan
    gaps: list[str]                     # Table/column names identified as missing
    gap_schema: str                     # Schema docs fetched for gaps
    plan_iterations: int                # Loop guard (max 1)


class NLReportingState(TypedDict):
    # ── Inputs ──────────────────────────────────────────────────────────────
    question: str
    user_id: int
    user_role: str
    period: str | None                  # e.g. "last month", "this quarter"

    # ── Schema retrieval (from SchemaAgent subgraph) ─────────────────────
    sub_queries: list[str]
    retrieved_tables: list[str]
    expanded_tables: list[str]
    schema_context: str

    # ── Planning (from PlannerAgent subgraph) ────────────────────────────
    sql_plan: str

    # ── SQL generation / repair loop ─────────────────────────────────────
    sql: str
    validation_error: str               # Last sqlglot error (if any)
    repair_attempts: int                # Repair loop guard (max 3)

    # ── Execution ────────────────────────────────────────────────────────
    query_plan: str                     # EXPLAIN output (dry run)
    result_columns: list[str]
    result_rows: list[list[Any]]
    row_count: int
    truncated: bool

    # ── Final output ─────────────────────────────────────────────────────
    formatted_answer: str
    follow_up_suggestions: Annotated[list[str], operator.add]  # accumulated across nodes

    # ── Error state ──────────────────────────────────────────────────────
    error: str                          # Pipeline-level error (empty = success)
    pipeline_stage: str                 # Last stage reached (for debugging)
