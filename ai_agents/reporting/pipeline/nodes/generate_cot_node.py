"""
generate_cot_node — single expensive-model call that reasons step-by-step
(chain-of-thought) then writes SQL.

Replaces the two-call draft_plan → generate sequence, saving one full gpt-4o /
Sonnet call and one schema context transmission per request.

The model outputs its plan as SQL line comments (-- 1. ...) immediately before
the SELECT.  Comments are valid SQL — they pass unchanged through validate_node,
dry_run_node (EXPLAIN), and execute_node (cursor.execute).

Schema compression: when context > 8 000 chars we strip the "Purpose:" and
"Example SQL:" lines (those facts are already baked into the system prompt
below), cutting schema tokens by ~55 % on large multi-table queries.
"""
import logging
import re

from langchain_core.messages import SystemMessage, HumanMessage

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ..state import NLReportingState

logger = logging.getLogger(__name__)

# ── Schema compression thresholds ────────────────────────────────────────────
_SCHEMA_COMPRESS_THRESHOLD = 8_000   # chars; below this keep full docs
_SCHEMA_CAP = 12_000                 # hard cap after stripping noise

# ── System prompt (plan + generate merged) ───────────────────────────────────
_GENERATE_COT_SYSTEM = """
You are a PostgreSQL expert writing queries for a project management SaaS database.
Given a business analytics question and the relevant database schema, think step by
step then write a single correct, production-ready SELECT query.

OUTPUT FORMAT — respond with EXACTLY this structure, nothing else:
-- Plan:
-- 1. <primary table(s) to query>
-- 2. <JOINs required and FK columns>
-- 3. <aggregation / GROUP BY>
-- 4. <WHERE / HAVING filters including date range>
SELECT ...

STRICT RULES:
- Plan lines use SQL comment prefix (--) so they are valid SQL
- The SELECT must follow the plan with NO blank line between them
- Output ONLY the plan comments + SELECT — no markdown fences, no explanation
- Use ONLY SELECT — no INSERT / UPDATE / DELETE / DROP
- Use ONLY the exact table and column names listed in the Database Schema
- Qualify ALL column references with table aliases (e.g. b.total_amount)
- Use COALESCE for nullable numeric columns (e.g. COALESCE(SUM(b.total_amount), 0))
- Add LIMIT 500 for row-level queries; omit LIMIT for aggregated totals
- Use PostgreSQL date functions: DATE_TRUNC, EXTRACT, NOW(), CURRENT_DATE
- For INTERVAL duration: EXTRACT(EPOCH FROM col) / 3600 gives hours
- For date range filters: col >= 'start' AND col <= 'end'
- No trailing semicolon

KEY TABLE RELATIONSHIPS (use these exact FK column names):
- billing_bill.client_id → user_user.id
- billing_invoicecoline.invoice_id → billing_bill.id
- billing_invoicecoline.customer_order_id → client_order.id
- billing_invoiceproductlineitem.invoice_id → billing_bill.id
- billing_invoiceproductlineitem.product_id → inventory_product.id
- billing_invoicepayment.invoice_id → billing_bill.id
- client_order.client_id → user_user.id
- client_orderitem.order_id → client_order.id
- client_orderitem.product_id → inventory_product.id
- purchase_order_order.vendor_id → purchase_order_vendor.id
- purchase_order_orderitem.order_id → purchase_order_order.id
- purchase_order_orderitem.product_id → inventory_product.id
- project_project.created_by_id → user_user.id
- project_task.assignee_id → user_user.id
- project_task.project_id → project_project.id
- project_timetracker.user_id → user_user.id
- project_timetracker.task_id → project_task.id
- inventory_stockmovement.product_id → inventory_product.id
- inventory_inventorylocation.product_id → inventory_product.id
- quoting_quote.client_id → user_user.id
- quoting_quote.project_id → project_project.id
- quoting_quotelineitem.quote_id → quoting_quote.id
- quoting_quotelineitem.product_id → inventory_product.id
- quoting_quoteserviceline.quote_id → quoting_quote.id

CRITICAL COLUMN FACTS — never guess, use only these:
- billing_bill: total_amount, bill_date, status (draft/approved/sent/paid/deposited/cancelled). Outstanding AR = status IN ('approved','sent')
- billing_invoicepayment: amount, created_at (payment date). NO paid_at column.
- billing_invoicecoline: amount (revenue/price), unit_cost (cost), quantity. Margin = amount - (unit_cost * quantity)
- client_order: NO total_amount column. Totals from billing_invoicecoline. status: pending/confirmed/in_progress/in_delivery/incomplete/delivered/billed/paid/cancelled
- purchase_order_order: NO total_amount column. Spend = SUM(purchase_order_orderitem.amount). Has: order_date, placed_at, delivered_at, status
- purchase_order_orderitem: amount (line total), unit_cost, quantity
- purchase_order_vendor: lead_time_days (stored integer). Has: name, email
- project_task: status: awaiting_approval/pending/in_progress/blocked/paused/submitted/review/revisions_required/completed/cancelled/archived. Use completed_at for completion date.
- project_timetracker: total_duration (INTERVAL), date (DateField for period filtering)
- inventory_product: alert_on_quantity = reorder threshold. NO quantity_on_hand column.
- inventory_inventorylocation: quantity = current stock at that location
- inventory_stockmovement: quantity_delta (positive=in, negative=out), performed_at, movement_type: adjustment/shipment_in/shipment_out

CRITICAL COLUMN FACTS — quoting tables:
- quoting_quote: total, subtotal, status (draft/sent/approved/rejected/expired/converted), quote_date, expiry_date. Margin = total - SUM(line_total assembled_costs)
- quoting_quotelineitem: line_total (unit_price×qty + one_time_fees), client_unit_price, assembled_cost (cost basis), quantity, category, blank_cost, print_cost, decoration_cost. Margin per line = line_total - (assembled_cost * quantity)
- quoting_quoteserviceline: line_total, client_rate, vendor_rate (margin = client_rate - vendor_rate)
- Conversion to order: quoting_quote.converted_order_id → client_order.id (NULL if not converted)
- Quote revisions: quoting_quote.parent_quote_id → quoting_quote.id (revision chain)

DATE COLUMN GUIDE — use the right column per table:
- billing_bill → bill_date
- billing_invoicepayment → created_at
- client_order → created_at
- purchase_order_order → order_date or placed_at; delivered_at for lead time
- project_task → completed_at (completion), created_at (creation)
- project_timetracker → date (DateField)
- inventory_stockmovement → performed_at
- quoting_quote → quote_date (issue date), created_at (system creation)
- all others → created_at
"""


def _compress_schema(schema: str) -> str:
    """
    Strip verbose-but-redundant sections when schema is large.

    Below _SCHEMA_COMPRESS_THRESHOLD the full document is returned unchanged so
    small queries keep maximum context.  Above the threshold we strip:
      - "Purpose: ..." lines  (already encoded in _GENERATE_COT_SYSTEM column facts)
      - "Example SQL: ..." lines  (same — FK/column facts already in system prompt)
    Then hard-cap the result at _SCHEMA_CAP.

    Typical savings: ~600 chars/table × 12 tables = 7 200 chars removed, which
    brings a 16-table context from ~17 600 chars down to ~8 000 chars (~2 000 tokens).
    """
    if len(schema) <= _SCHEMA_COMPRESS_THRESHOLD:
        return schema
    stripped = re.sub(r'\nPurpose:[^\n]*', '', schema)
    stripped = re.sub(r'\nExample SQL:[^\n]*', '', stripped)
    stripped = re.sub(r'\n{3,}', '\n\n', stripped)  # collapse blank lines
    return stripped[:_SCHEMA_CAP]


def _extract_sql(raw: str) -> str:
    """
    Extract the SELECT / WITH statement from a CoT response.

    We discard the plan comments (-- 1. ...) and any preamble text so that
    validate_sql receives clean SQL.  This avoids two provider-compatibility
    issues:

    1. validate_sql's _DANGEROUS_PATTERNS regex runs on the raw text.  A plan
       comment like "-- no DELETE or DROP needed" would incorrectly trigger a
       "Forbidden keyword" error.

    2. Both Anthropic and OpenAI sometimes add a prose preamble before the SQL
       ("Here is the query:").  Searching for the first SELECT/WITH line handles
       this uniformly for both providers.
    """
    # Strip markdown fences first (```sql ... ```)
    if "```" in raw:
        lines = raw.split("\n")
        raw = "\n".join(ln for ln in lines if not ln.startswith("```")).strip()

    # Find the first SELECT or WITH (CTE) line, skipping plan comments and prose
    lines = raw.split("\n")
    for i, line in enumerate(lines):
        upper = line.strip().upper()
        if upper.startswith("SELECT") or upper.startswith("WITH "):
            return "\n".join(lines[i:]).strip()

    # Fallback: return as-is and let validate_node surface the error
    return raw.strip()


def _trunc(s: str, n: int = 120) -> str:
    if not s:
        return ""
    return (s.replace("\n", " "))[:n] + ("…" if len(s) > n else "")


def generate_cot_node(state: NLReportingState) -> dict:
    question = state.get("question", "")
    raw_schema = state.get("schema_context", "")
    schema = _compress_schema(raw_schema)

    all_tables = list({
        *state.get("retrieved_tables", []),
        *state.get("expanded_tables", []),
    })
    tables_hint = (
        f"\nAvailable tables for this query: {', '.join(sorted(all_tables))}"
        if all_tables else ""
    )

    logger.debug(
        "[generate_cot] START | question=%r schema_chars=%d→%d tables=%s",
        _trunc(question), len(raw_schema), len(schema), sorted(all_tables),
    )

    prompt = (
        f"Question: {question}\n"
        f"{tables_hint}\n\n"
        f"Database Schema:\n{schema}"
    )

    if state.get("period"):
        from ..period_utils import parse_period
        start, end = parse_period(state["period"])
        prompt += (
            f"\n\nDate range: {start} to {end}"
            f" — apply as a WHERE filter using the correct date column for each table."
        )

    try:
        # max_tokens=1_500 is enough for a 4-step plan + any realistic SQL query.
        # The old split approach used 4_000 + 4_000 across two separate calls.
        response = invoke_with_trace(
            get_llm(fast=False, max_tokens=1_500),
            [
                SystemMessage(content=_GENERATE_COT_SYSTEM),
                HumanMessage(content=prompt),
            ],
            operation_name="nl_generate_sql_cot",
            agent_name="nl_reporting",
            phase="llm",
            fast=False,
        )
        sql = _extract_sql(response.content)

        logger.info(
            "[generate_cot] OK | schema_chars=%d sql_chars=%d sql_preview=%r",
            len(schema), len(sql), _trunc(sql),
        )
        return {"sql": sql, "repair_attempts": 0, "pipeline_stage": "generate"}

    except Exception as exc:
        logger.error(
            "[generate_cot] FAIL | question=%r error=%s",
            _trunc(question), exc,
            exc_info=True,
        )
        return {"error": f"SQL generation failed: {exc}", "pipeline_stage": "generate"}
