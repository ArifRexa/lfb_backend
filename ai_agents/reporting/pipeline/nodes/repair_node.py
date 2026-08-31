"""
repair_node — ask Sonnet to fix validation errors in the SQL.
Max 3 repair attempts before giving up.
"""
import logging

from langchain_core.messages import SystemMessage, HumanMessage

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ..state import NLReportingState

logger = logging.getLogger(__name__)

_MAX_REPAIRS = 3

_REPAIR_SYSTEM = """
You are a PostgreSQL expert fixing a SQL query.
The query failed validation with the error shown below.
Return ONLY the corrected SQL — no markdown, no explanation.

Constraints:
- Must be a single SELECT statement
- No INSERT/UPDATE/DELETE/DROP/CREATE
- No access to blocked tables (auth_user, django_session, etc.)
"""


def _trunc(s: str, n: int = 200) -> str:
    if not s:
        return ""
    s = s.replace("\n", " ")
    return s[:n] + "…" if len(s) > n else s


def repair_node(state: NLReportingState) -> dict:
    attempts = state.get("repair_attempts", 0) + 1
    validation_error = state.get("validation_error", "unknown")
    broken_sql = state.get("sql", "")

    logger.info(
        "[repair] START | attempt=%d/%d validation_error=%r broken_sql=%r",
        attempts, _MAX_REPAIRS, _trunc(validation_error, 150), _trunc(broken_sql),
    )

    if attempts > _MAX_REPAIRS:
        logger.error(
            "[repair] EXHAUSTED | max_attempts=%d last_error=%r broken_sql=%r",
            _MAX_REPAIRS, _trunc(validation_error, 150), _trunc(broken_sql),
        )
        return {
            "error": (
                f"SQL could not be repaired after {_MAX_REPAIRS} attempts. "
                f"Last error: {validation_error}"
            ),
            "repair_attempts": attempts,
            "pipeline_stage": "repair",
        }

    prompt = (
        f"Original question: {state.get('question', '')}\n\n"
        f"Broken SQL:\n{broken_sql}\n\n"
        f"Validation error: {validation_error}\n\n"
        f"Schema context:\n{state.get('schema_context', '')[:6000]}"
    )

    try:
        # fast=True: repair is a mechanical fix (wrong column name / missing alias).
        # Haiku / gpt-4o-mini handles this well and saves up to 3 expensive calls.
        # max_tokens=800: SQL output never exceeds ~500 tokens.
        response = invoke_with_trace(
            get_llm(fast=True, max_tokens=800),
            [
                SystemMessage(content=_REPAIR_SYSTEM),
                HumanMessage(content=prompt),
            ],
            operation_name="nl_repair_sql",
            agent_name="nl_reporting",
            phase="llm",
            fast=True,
        )
        fixed_sql = response.content.strip()
        if fixed_sql.startswith("```"):
            lines = fixed_sql.split("\n")
            fixed_sql = "\n".join(l for l in lines if not l.startswith("```")).strip()

        logger.info(
            "[repair] OK | attempt=%d/%d fixed_sql_chars=%d fixed_preview=%r",
            attempts, _MAX_REPAIRS, len(fixed_sql), _trunc(fixed_sql),
        )
        return {
            "sql": fixed_sql,
            "validation_error": "",
            "repair_attempts": attempts,
            "pipeline_stage": "repair",
        }

    except Exception as exc:
        logger.error(
            "[repair] FAIL | attempt=%d/%d error=%s broken_sql=%r",
            attempts, _MAX_REPAIRS, exc, _trunc(broken_sql),
            exc_info=True,
        )
        return {
            "error": f"Repair LLM failed: {exc}",
            "repair_attempts": attempts,
            "pipeline_stage": "repair",
        }
