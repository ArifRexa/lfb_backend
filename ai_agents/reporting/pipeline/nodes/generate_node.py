"""
generate_node — ask Sonnet to write the SQL query from the plan + schema.
"""
import logging

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import SystemMessage, HumanMessage

from ..state import NLReportingState

logger = logging.getLogger(__name__)

_sonnet = ChatAnthropic(model="claude-sonnet-4-6")

_GENERATE_SYSTEM = """
You are a PostgreSQL expert.
Given a business analytics question, a step-by-step SQL plan, and the relevant
database schema, write a single correct, production-ready SELECT query.

Rules:
- Output ONLY the raw SQL — no markdown fences, no explanation
- Use only SELECT statements — absolutely no INSERT/UPDATE/DELETE/DROP
- Qualify all column references with table aliases to avoid ambiguity
- Use COALESCE for nullable numeric columns
- Add a LIMIT 500 clause unless the question clearly asks for aggregated totals
- Use PostgreSQL date functions (DATE_TRUNC, EXTRACT, etc.)
- For duration fields stored as INTERVAL, use EXTRACT(EPOCH FROM ...) / 3600 to get hours
"""


def _trunc(s: str, n: int = 120) -> str:
    if not s:
        return ""
    s = s.replace("\n", " ")
    return s[:n] + "…" if len(s) > n else s


def generate_node(state: NLReportingState) -> dict:
    question = state.get("question", "")
    plan = state.get("sql_plan", "")
    schema = state.get("schema_context", "")

    logger.debug(
        "[generate] START | question=%r plan_chars=%d schema_chars=%d",
        _trunc(question), len(plan), len(schema),
    )

    prompt = (
        f"Question: {question}\n\n"
        f"Execution Plan:\n{plan}\n\n"
        f"Database Schema:\n{schema}"
    )

    if state.get("period"):
        from ..period_utils import parse_period
        start, end = parse_period(state["period"])
        prompt += f"\n\nDate range: {start} to {end} (use these as the WHERE date bounds)"

    try:
        response = _sonnet.invoke([
            SystemMessage(content=_GENERATE_SYSTEM),
            HumanMessage(content=prompt),
        ])
        sql = response.content.strip()
        if sql.startswith("```"):
            lines = sql.split("\n")
            sql = "\n".join(l for l in lines if not l.startswith("```")).strip()

        logger.info(
            "[generate] OK | sql_chars=%d sql_preview=%r",
            len(sql), _trunc(sql),
        )
        return {"sql": sql, "repair_attempts": 0, "pipeline_stage": "generate"}

    except Exception as exc:
        logger.error(
            "[generate] FAIL | question=%r error=%s",
            _trunc(question), exc,
            exc_info=True,
        )
        return {"error": f"SQL generation failed: {exc}", "pipeline_stage": "generate"}
