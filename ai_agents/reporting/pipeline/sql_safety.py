"""
SQL safety layer: AST-based SELECT-only validation and user scope injection.

Uses sqlglot for reliable AST parsing (no regex hacks).
Raises ValueError with a human-readable reason on any violation.
"""
import logging
import re

import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)

# Tables that must NEVER appear in any generated query (write tables, auth tables, etc.)
_BLOCKED_TABLES = frozenset(
    {
        "auth_user",
        "django_session",
        "django_admin_log",
        "authtoken_token",
        "ai_agents_session",
        "ai_agents_message",
    }
)

# Only these statement types are permitted
_ALLOWED_STATEMENT_TYPES = (exp.Select,)

# Dangerous SQL functions/keywords — belt-and-suspenders after AST check
_DANGEROUS_PATTERNS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|TRUNCATE|EXEC|EXECUTE|GRANT|REVOKE|COPY)\b",
    re.IGNORECASE,
)


def validate_sql(sql: str) -> str:
    """
    Parse and validate SQL using sqlglot.

    Returns the normalised SQL string if safe.
    Raises ValueError with a reason if validation fails.
    """
    sql = sql.strip().rstrip(";")

    # Fast pre-check on raw text
    m = _DANGEROUS_PATTERNS.search(sql)
    if m:
        raise ValueError(f"Forbidden keyword detected: {m.group(0)}")

    try:
        statements = sqlglot.parse(sql, dialect="postgres")
    except sqlglot.errors.ParseError as exc:
        raise ValueError(f"SQL parse error: {exc}") from exc

    if not statements:
        raise ValueError("No SQL statement found.")

    if len(statements) > 1:
        raise ValueError("Only a single SQL statement is permitted per query.")

    stmt = statements[0]

    if not isinstance(stmt, _ALLOWED_STATEMENT_TYPES):
        raise ValueError(
            f"Only SELECT statements are allowed. Got: {type(stmt).__name__}"
        )

    # Inspect all table references for blocked names
    for table_expr in stmt.find_all(exp.Table):
        name = table_expr.name.lower()
        if name in _BLOCKED_TABLES:
            raise ValueError(f"Access to table '{name}' is not permitted.")

    # Reject subquery writes: INSERT INTO ... SELECT
    for node in stmt.walk():
        if isinstance(node, (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create)):
            raise ValueError("Write operations embedded in SELECT are not permitted.")

    return sql


def inject_user_scope(sql: str, user_id: int, role: str) -> str:
    """
    Inject user-scoping WHERE conditions so the SQL only returns data
    visible to the requesting user.

    Strategy:
    - super_admin / admin / owner / manager_project: no restriction — sees all rows.
    - Staff / lower roles: filter by created_by_id or assignee_id where applicable.

    This is a best-effort injection. For Tier-2 usage, prefer ORM-level scoping
    via the ORM tools which enforce row-level security natively.
    """
    _ADMIN_ROLES = {"super_admin", "admin", "owner", "manager_project"}
    if role in _ADMIN_ROLES:
        return sql  # Admins see everything

    # Wrap the original query as a CTE so we can add a top-level WHERE
    # Only inject if the outer SELECT has no existing created_by_id clause
    if "created_by_id" in sql.lower():
        # Already scoped — trust it
        return sql

    scoped = (
        f"WITH _base AS ({sql}) "
        f"SELECT * FROM _base "
        f"WHERE created_by_id = {int(user_id)} "
        f"OR assignee_id = {int(user_id)}"
    )
    logger.debug("Injected user scope for user_id=%s", user_id)
    return scoped
