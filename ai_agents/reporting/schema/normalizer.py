import logging
from langchain_core.messages import SystemMessage, HumanMessage

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace

logger = logging.getLogger(__name__)

# Example SQL queries shown in embeddings to help the LLM generate better SQL.
# All queries use VERIFIED column names from live model introspection.
# Cover all 16 REPORTING_TABLES so every table has at least one reference pattern.
_EXAMPLE_QUERIES: dict[str, str] = {
    # ── Billing ──────────────────────────────────────────────────────────────
    # billing_bill.status values: draft, approved, sent, paid, deposited, cancelled
    # Outstanding AR = status IN ('approved', 'sent')
    # Use bill_date for date filtering
    "billing_bill": (
        "SELECT b.client_id, u.email AS client_email, "
        "SUM(b.total_amount) AS total_invoiced "
        "FROM billing_bill b "
        "JOIN user_user u ON u.id = b.client_id "
        "WHERE b.bill_date >= '2026-01-01' AND b.status IN ('sent', 'paid', 'deposited') "
        "GROUP BY b.client_id, u.email ORDER BY total_invoiced DESC"
    ),
    # billing_invoicecoline: revenue=amount, cost=unit_cost*quantity (both columns exist)
    "billing_invoicecoline": (
        "SELECT co.id AS order_id, u.email AS client, "
        "SUM(cl.amount) AS revenue, "
        "SUM(cl.unit_cost * cl.quantity) AS cost, "
        "SUM(cl.amount) - SUM(cl.unit_cost * cl.quantity) AS gross_profit "
        "FROM billing_invoicecoline cl "
        "JOIN billing_bill b ON b.id = cl.invoice_id "
        "JOIN client_order co ON co.id = cl.customer_order_id "
        "JOIN user_user u ON u.id = co.client_id "
        "WHERE b.bill_date >= '2026-01-01' "
        "GROUP BY co.id, u.email ORDER BY revenue DESC"
    ),
    "billing_invoiceproductlineitem": (
        "SELECT p.name AS product, "
        "SUM(li.quantity) AS qty_sold, "
        "SUM(li.unit_price * li.quantity) AS revenue "
        "FROM billing_invoiceproductlineitem li "
        "JOIN inventory_product p ON p.id = li.product_id "
        "JOIN billing_bill b ON b.id = li.invoice_id "
        "WHERE b.bill_date >= '2026-01-01' "
        "GROUP BY p.name ORDER BY revenue DESC"
    ),
    # billing_invoicepayment: cash actually received. Use created_at for payment date.
    # NO paid_at column on this table — use created_at.
    "billing_invoicepayment": (
        "SELECT SUM(p.amount) AS cash_collected "
        "FROM billing_invoicepayment p "
        "WHERE p.created_at >= '2026-05-01' AND p.created_at < '2026-06-01'"
    ),
    # ── Client orders ─────────────────────────────────────────────────────────
    # client_order has NO total_amount column — totals come from billing_invoicecoline
    # client_order.status: pending, confirmed, in_progress, in_delivery,
    #   incomplete, delivered, billed, paid, cancelled
    "client_order": (
        "SELECT u.email AS client, COUNT(co.id) AS order_count "
        "FROM client_order co "
        "JOIN user_user u ON u.id = co.client_id "
        "WHERE co.created_at >= '2026-01-01' "
        "GROUP BY u.email ORDER BY order_count DESC"
    ),
    "client_orderitem": (
        "SELECT p.name AS product, "
        "SUM(oi.quantity) AS total_qty "
        "FROM client_orderitem oi "
        "JOIN inventory_product p ON p.id = oi.product_id "
        "GROUP BY p.name ORDER BY total_qty DESC"
    ),
    # ── Purchase orders ───────────────────────────────────────────────────────
    # IMPORTANT: purchase_order_order has NO total_amount column.
    # Spend totals must come from purchase_order_orderitem.amount
    # purchase_order_vendor has lead_time_days as a direct stored integer column
    "purchase_order_order": (
        "SELECT v.name AS vendor, COUNT(o.id) AS order_count, "
        "AVG(EXTRACT(EPOCH FROM (o.delivered_at - o.placed_at)) / 86400) AS avg_lead_days "
        "FROM purchase_order_order o "
        "JOIN purchase_order_vendor v ON v.id = o.vendor_id "
        "WHERE o.delivered_at IS NOT NULL "
        "GROUP BY v.name ORDER BY avg_lead_days DESC"
    ),
    # Use purchase_order_orderitem.amount for all PO spend calculations
    "purchase_order_orderitem": (
        "SELECT v.name AS vendor, "
        "SUM(oi.amount) AS total_spend, SUM(oi.quantity) AS total_qty "
        "FROM purchase_order_orderitem oi "
        "JOIN purchase_order_order o ON o.id = oi.order_id "
        "JOIN purchase_order_vendor v ON v.id = o.vendor_id "
        "WHERE o.order_date >= '2026-01-01' "
        "GROUP BY v.name ORDER BY total_spend DESC"
    ),
    # purchase_order_vendor: lead_time_days is a stored column (not calculated)
    "purchase_order_vendor": (
        "SELECT v.name, v.lead_time_days, COUNT(o.id) AS total_orders "
        "FROM purchase_order_vendor v "
        "LEFT JOIN purchase_order_order o ON o.vendor_id = v.id "
        "GROUP BY v.name, v.lead_time_days ORDER BY total_orders DESC"
    ),
    # ── Projects & tasks ──────────────────────────────────────────────────────
    "project_project": (
        "SELECT status, COUNT(*) AS count "
        "FROM project_project GROUP BY status ORDER BY count DESC"
    ),
    # project_task.status: awaiting_approval, pending, in_progress, blocked,
    #   paused, submitted, review, revisions_required, completed, cancelled, archived
    # Use completed_at for task completion date (NOT updated_at)
    "project_task": (
        "SELECT u.email AS assignee, COUNT(t.id) AS tasks_completed "
        "FROM project_task t "
        "JOIN user_user u ON u.id = t.assignee_id "
        "WHERE t.status = 'completed' AND t.completed_at >= '2026-05-01' "
        "GROUP BY u.email ORDER BY tasks_completed DESC"
    ),
    # project_timetracker: use the date column (DateField) for period filtering
    "project_timetracker": (
        "SELECT u.email, u.name, "
        "EXTRACT(EPOCH FROM SUM(tt.total_duration)) / 3600 AS hours_logged "
        "FROM project_timetracker tt "
        "JOIN user_user u ON u.id = tt.user_id "
        "WHERE tt.date >= '2026-01-01' "
        "GROUP BY u.email, u.name ORDER BY hours_logged DESC"
    ),
    # ── Inventory ─────────────────────────────────────────────────────────────
    # inventory_product has alert_on_quantity (reorder threshold), NOT reorder_point.
    # There is NO quantity_on_hand column on inventory_product.
    # Current stock is in inventory_inventorylocation.quantity (sum per product).
    "inventory_product": (
        "SELECT p.name, p.alert_on_quantity AS reorder_threshold, "
        "COALESCE(SUM(il.quantity), 0) AS current_stock "
        "FROM inventory_product p "
        "LEFT JOIN inventory_inventorylocation il ON il.product_id = p.id "
        "GROUP BY p.name, p.alert_on_quantity "
        "HAVING COALESCE(SUM(il.quantity), 0) < p.alert_on_quantity "
        "ORDER BY current_stock ASC"
    ),
    # inventory_stockmovement: use performed_at for date filtering (NOT created_at)
    # movement_type: adjustment, shipment_in, shipment_out
    # quantity_delta: positive=stock added, negative=stock removed
    "inventory_stockmovement": (
        "SELECT p.name AS product, sm.movement_type, "
        "SUM(sm.quantity_delta) AS net_quantity_change "
        "FROM inventory_stockmovement sm "
        "JOIN inventory_product p ON p.id = sm.product_id "
        "WHERE sm.performed_at >= '2026-05-01' "
        "GROUP BY p.name, sm.movement_type"
    ),
    # inventory_inventorylocation: quantity = current stock at that location
    "inventory_inventorylocation": (
        "SELECT p.name AS product, SUM(il.quantity) AS total_stock "
        "FROM inventory_inventorylocation il "
        "JOIN inventory_product p ON p.id = il.product_id "
        "GROUP BY p.name ORDER BY total_stock DESC"
    ),
    # ── Users ─────────────────────────────────────────────────────────────────
    "user_user": (
        "SELECT role, COUNT(*) AS count "
        "FROM user_user WHERE is_active = true GROUP BY role"
    ),
}

_AI_DESCRIPTION_SYSTEM = """
You are a database documentation expert. Given a Django model's table name,
verbose name, and list of fields, write a 2-3 sentence description of:
1. What business data this table stores
2. When to use it for analytics queries (what questions it can answer)
3. Any important fields or patterns to know

Be specific and use business language. Focus on what analytics queries this table
enables, not on technical database details.
Write ONLY the description — no titles, no markdown, no preamble.
"""


class SchemaDocumentNormalizer:
    """
    Converts Django model introspection data into rich semantic text documents
    suitable for embedding + RAG retrieval.

    Description priority:
    1. Model class docstring (if >= 40 chars) — most accurate, written by dev
    2. AI-generated description via Haiku — for tables lacking good docstrings
    3. Fallback: verbose_name (plain Django default)

    Columns use field help_text when available, otherwise field type only.
    This makes embeddings fully dynamic — no hardcoded description dict needed.
    """

    def normalize(self, schema_data: list[dict]) -> list[dict]:
        documents = []
        for table in schema_data:
            content = self._build_document(table)
            documents.append({
                "id": table["table"],
                "content": content,
                "metadata": {
                    "table": table["table"],
                    "model": table["model"],
                    "app": table["app"],
                },
            })
        return documents

    def _build_document(self, table: dict) -> str:
        description = self._get_description(table)
        lines = [
            f"Table: {table['table']}",
            f"Model: {table['model']} (app: {table['app']})",
            "",
            f"Purpose: {description}",
            "",
            "Columns:",
        ]

        for field in table["fields"]:
            col = f"  - {field['column']} ({field['type']}"
            if field["null"]:
                col += ", nullable"
            col += ")"
            if field["help_text"]:
                col += f" — {field['help_text']}"
            if field.get("choices"):
                vals = ", ".join(c["value"] for c in field["choices"])
                col += f" — allowed values: {vals}"
            lines.append(col)

        if table["relationships"]:
            lines.append("")
            lines.append("Relationships (Foreign Keys):")
            for rel in table["relationships"]:
                lines.append(
                    f"  - {rel['column']} → {rel['target_table']}"
                    f" ({rel['relation_type']})"
                )

        example = _EXAMPLE_QUERIES.get(table["table"])
        if example:
            lines.append("")
            lines.append(f"Example SQL: {example}")

        return "\n".join(lines)

    def _get_description(self, table: dict) -> str:
        # 1. Use model docstring if it's meaningful (written by the dev)
        docstring = table.get("docstring", "")
        if docstring and len(docstring.strip()) >= 40:
            return docstring.strip().split("\n")[0]  # first line only

        # 2. Fall back to Haiku-generated description
        return self._ai_generate_description(table)

    def _ai_generate_description(self, table: dict) -> str:
        field_summary = ", ".join(
            f"{f['column']} ({f['type']})" for f in table["fields"][:18]
        )
        prompt = (
            f"Table: {table['table']}\n"
            f"Django model: {table['model']} (verbose name: {table['verbose_name']})\n"
            f"Fields: {field_summary}"
        )
        try:
            response = invoke_with_trace(
                get_llm(fast=True),
                [
                    SystemMessage(content=_AI_DESCRIPTION_SYSTEM),
                    HumanMessage(content=prompt),
                ],
                operation_name="nl_generate_table_description",
                agent_name="nl_reporting",
                phase="llm",
                fast=True,
            )
            return response.content.strip()
        except Exception as exc:
            logger.warning(
                "Haiku description generation failed for %s: %s",
                table["table"], exc,
            )
            return table["verbose_name"]
