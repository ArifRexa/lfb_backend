"""
execute_node — run the validated SQL and store raw results.
"""
import logging

from ..db_executor import execute_query
from ..sql_safety import inject_user_scope
from ..state import NLReportingState

logger = logging.getLogger(__name__)


def _trunc(s: str, n: int = 200) -> str:
    if not s:
        return ""
    s = s.replace("\n", " ")
    return s[:n] + "…" if len(s) > n else s


def execute_node(state: NLReportingState) -> dict:
    sql = state.get("sql", "")
    user_id = state.get("user_id")
    user_role = state.get("user_role", "")

    logger.debug(
        "[execute] START | user_id=%s user_role=%r sql_preview=%r",
        user_id, user_role, _trunc(sql, 120),
    )

    if not sql:
        logger.error("[execute] FAIL | no sql to execute — upstream node produced empty output")
        return {"error": "No SQL to execute.", "pipeline_stage": "execute"}

    scoped_sql = inject_user_scope(sql, user_id, user_role)
    if scoped_sql != sql:
        logger.debug("[execute] user scope injected | user_id=%s", user_id)

    try:
        result = execute_query(scoped_sql)
        logger.info(
            "[execute] OK | rows=%d truncated=%s columns=%s",
            result["row_count"], result["truncated"], result["columns"],
        )
        return {
            "result_columns": result["columns"],
            "result_rows": result["rows"],
            "row_count": result["row_count"],
            "truncated": result["truncated"],
            "pipeline_stage": "execute",
        }
    except Exception as exc:
        logger.error(
            "[execute] FAIL | user_id=%s error=%s scoped_sql=%r",
            user_id, exc, _trunc(scoped_sql),
            exc_info=True,
        )
        return {
            "error": f"Query execution failed: {exc}",
            "pipeline_stage": "execute",
        }
