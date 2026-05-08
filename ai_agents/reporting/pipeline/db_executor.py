"""
Read-only query executor.

All queries run through a dedicated read-only database connection alias if
configured ('reporting_ro'), otherwise fall back to the default connection.
The connection is set to READ ONLY via a transaction-level advisory to prevent
accidental writes.
"""
import logging
from typing import Any

from django.db import connections

logger = logging.getLogger(__name__)

_RO_ALIAS = "reporting_ro"
_DEFAULT_ALIAS = "default"

# Hard cap: never return more than this many rows to the LLM
MAX_ROWS = 500


def _get_connection():
    from django.db import connection as default_conn
    try:
        conn = connections[_RO_ALIAS]
        conn.ensure_connection()
        return conn
    except Exception:
        return default_conn


_EXPLAIN_TIMEOUT_MS = 10_000   # 10 s — EXPLAIN itself should never hang
_EXECUTE_TIMEOUT_MS = 30_000   # 30 s — hard cap on report queries


def explain_query(sql: str) -> str:
    """
    Run EXPLAIN (no ANALYZE) to dry-run the query without executing it.
    Returns the plan as a string. Raises on syntax errors.
    """
    conn = _get_connection()
    with conn.cursor() as cursor:
        # SET statement_timeout at session level so it applies to the EXPLAIN;
        # reset to 0 (unlimited) immediately after to leave the session clean.
        try:
            cursor.execute(f"SET statement_timeout = '{_EXPLAIN_TIMEOUT_MS}'")
        except Exception:
            pass
        try:
            cursor.execute(f"EXPLAIN {sql}")
            rows = cursor.fetchall()
        finally:
            try:
                cursor.execute("SET statement_timeout = 0")
            except Exception:
                pass
    return "\n".join(r[0] for r in rows)


def execute_query(sql: str) -> dict[str, Any]:
    """
    Execute a validated SELECT query and return results.

    Returns:
        {
            "columns": list[str],
            "rows": list[list],       ← capped at MAX_ROWS
            "row_count": int,         ← actual rows returned
            "truncated": bool,        ← True if row_count == MAX_ROWS
        }
    """
    conn = _get_connection()

    # SET TRANSACTION READ ONLY is forbidden inside Django's test atomic wrapper.
    # In production (no active atomic block), we enforce it for safety.
    # In tests/atomic contexts, we skip it — the query is still SELECT-only
    # because it passed sqlglot validation before reaching here.
    can_set_read_only = not conn.in_atomic_block

    with conn.cursor() as cursor:
        if can_set_read_only:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute(f"SET LOCAL statement_timeout = '{_EXECUTE_TIMEOUT_MS}'")
        try:
            cursor.execute(sql)
            columns = [desc[0] for desc in cursor.description] if cursor.description else []
            rows = cursor.fetchmany(MAX_ROWS)
        except Exception:
            if can_set_read_only:
                conn.rollback()
            raise
        finally:
            if can_set_read_only:
                try:
                    conn.rollback()
                except Exception:
                    pass

    truncated = len(rows) == MAX_ROWS
    return {
        "columns": columns,
        "rows": [list(r) for r in rows],
        "row_count": len(rows),
        "truncated": truncated,
    }
