"""
validate_node — sqlglot AST validation: SELECT-only, no blocked tables.
"""
import logging

from ..sql_safety import validate_sql
from ..state import NLReportingState

logger = logging.getLogger(__name__)


def _trunc(s: str, n: int = 200) -> str:
    if not s:
        return ""
    s = s.replace("\n", " ")
    return s[:n] + "…" if len(s) > n else s


def validate_node(state: NLReportingState) -> dict:
    sql = state.get("sql", "")
    attempt = state.get("repair_attempts", 0)

    logger.debug(
        "[validate] START | repair_attempt=%d sql_preview=%r",
        attempt, _trunc(sql, 120),
    )

    if not sql:
        logger.warning("[validate] FAIL | no sql — upstream generate_node produced empty output")
        return {
            "validation_error": "No SQL to validate.",
            "pipeline_stage": "validate",
        }

    try:
        clean_sql = validate_sql(sql)
        logger.info("[validate] OK | sql_chars=%d", len(clean_sql))
        return {
            "sql": clean_sql,
            "validation_error": "",
            "pipeline_stage": "validate",
        }
    except ValueError as exc:
        logger.warning(
            "[validate] REJECTED | repair_attempt=%d error=%r sql=%r",
            attempt, str(exc), _trunc(sql),
        )
        return {
            "validation_error": str(exc),
            "pipeline_stage": "validate",
        }
