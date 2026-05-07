"""
dry_run_node — run EXPLAIN on the query (no data access, catches syntax errors
that slipped past sqlglot and confirms the query plan).
"""
import logging

from ..db_executor import explain_query
from ..state import NLReportingState

logger = logging.getLogger(__name__)


def _trunc(s: str, n: int = 200) -> str:
    if not s:
        return ""
    s = s.replace("\n", " ")
    return s[:n] + "…" if len(s) > n else s


def dry_run_node(state: NLReportingState) -> dict:
    sql = state.get("sql", "")

    logger.debug("[dry_run] START | sql_preview=%r", _trunc(sql, 120))

    if not sql:
        logger.error("[dry_run] FAIL | no sql to EXPLAIN — upstream node produced empty output")
        return {"error": "No SQL for dry run.", "pipeline_stage": "dry_run"}

    try:
        plan = explain_query(sql)
        logger.info(
            "[dry_run] OK | plan_lines=%d first_line=%r",
            plan.count("\n") + 1, plan.split("\n")[0] if plan else "",
        )
        return {"query_plan": plan, "pipeline_stage": "dry_run"}

    except Exception as exc:
        logger.warning(
            "[dry_run] EXPLAIN_FAILED | will trigger repair | error=%s sql=%r",
            exc, _trunc(sql),
            exc_info=True,
        )
        return {
            "validation_error": f"EXPLAIN failed: {exc}",
            "query_plan": "",
            "pipeline_stage": "dry_run",
        }
