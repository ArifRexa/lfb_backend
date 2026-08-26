"""
generate_node — ask Sonnet to write the SQL query from the plan + schema.
"""
import logging

from langchain_core.messages import SystemMessage, HumanMessage

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.observability.invoke import invoke_with_trace
from ..state import NLReportingState

logger = logging.getLogger(__name__)

_GENERATE_SYSTEM = """
You are a PostgreSQL expert writing queries for a project management SaaS database.
Given a business analytics question, a step-by-step SQL plan, and the relevant
database schema, write a single correct, production-ready SELECT query.

STRICT RULES:
- Output ONLY the raw SQL — no markdown fences, no explanation, no trailing semicolon
- Use only SELECT statements — absolutely no INSERT/UPDATE/DELETE/DROP
- Use ONLY the exact table names and column names listed in the Database Schema below
- Qualify ALL column references with table aliases (e.g. b.total_amount, not total_amount)
- Use COALESCE for nullable numeric columns (e.g. COALESCE(SUM(b.total_amount), 0))
- Add a LIMIT 500 clause for row-level queries; omit LIMIT for aggregated totals
- Use PostgreSQL date functions: DATE_TRUNC, EXTRACT, NOW(), CURRENT_DATE
- For duration stored as INTERVAL: EXTRACT(EPOCH FROM col) / 3600 gives hours
- For date range filters prefer: col >= 'start' AND col <= 'end'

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

CRITICAL COLUMN FACTS — do not guess, use only these:
- billing_bill: total_amount (invoice total), bill_date (date), status (draft/approved/sent/paid/deposited/cancelled). Outstanding AR = status IN ('approved','sent')
- billing_invoicepayment: amount, created_at (payment date). NO paid_at column here.
- billing_invoicecoline: amount (revenue/price), unit_cost (cost), quantity. Margin = amount - (unit_cost * quantity)
- client_order: NO total_amount column. Totals come from billing_invoicecoline. status: pending/confirmed/in_progress/in_delivery/incomplete/delivered/billed/paid/cancelled
- purchase_order_order: NO total_amount column. Spend = SUM(purchase_order_orderitem.amount). Has: order_date, placed_at, delivered_at, status
- purchase_order_orderitem: amount (line total), unit_cost, quantity. Use this for all PO spend totals.
- purchase_order_vendor: lead_time_days (stored integer, not calculated). Has: name, email
- project_task: status values: awaiting_approval/pending/in_progress/blocked/paused/submitted/review/revisions_required/completed/cancelled/archived. Use completed_at (NOT updated_at) for completion date.
- project_timetracker: total_duration (INTERVAL), date (DateField, use this for period filtering)
- inventory_product: alert_on_quantity = reorder threshold (NOT reorder_point). NO quantity_on_hand column.
- inventory_inventorylocation: quantity = current stock at a location. SUM per product = total stock.
- inventory_stockmovement: quantity_delta (positive=in, negative=out), performed_at (date). movement_type: adjustment/shipment_in/shipment_out

DATE COLUMN GUIDE — use the right column per table:
- billing_bill → bill_date
- billing_invoicepayment → created_at (payment recorded date)
- client_order → created_at
- purchase_order_order → order_date or placed_at; delivered_at for lead time
- project_task → completed_at (for completion), created_at (for creation)
- project_timetracker → date (DateField)
- inventory_stockmovement → performed_at
- all others → created_at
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

    # Build available tables hint from schema retrieval
    all_tables = list({
        *state.get("retrieved_tables", []),
        *state.get("expanded_tables", []),
    })
    tables_hint = (
        f"\nAvailable tables for this query: {', '.join(sorted(all_tables))}"
        if all_tables else ""
    )

    prompt = (
        f"Question: {question}\n\n"
        f"Execution Plan:\n{plan}\n"
        f"{tables_hint}\n\n"
        f"Database Schema:\n{schema}"
    )

    if state.get("period"):
        from ..period_utils import parse_period
        start, end = parse_period(state["period"])
        prompt += (
            f"\n\nDate range: {start} to {end}"
            f" — apply this as a WHERE filter using the appropriate date column for each table."
        )

    try:
        response = invoke_with_trace(
            get_llm(fast=False),
            [
                SystemMessage(content=_GENERATE_SYSTEM),
                HumanMessage(content=prompt),
            ],
            operation_name="nl_generate_sql",
            agent_name="nl_reporting",
            phase="llm",
            fast=False,
        )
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
