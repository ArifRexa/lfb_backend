import logging
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import SystemMessage, HumanMessage

logger = logging.getLogger(__name__)

# Haiku — cheap, fast, used only once per table that lacks a good docstring
_haiku = ChatAnthropic(model="claude-haiku-4-5-20251001")

# Example SQL queries shown in embeddings to help the LLM generate better SQL
_EXAMPLE_QUERIES: dict[str, str] = {
    "billing_bill": (
        "SELECT SUM(total_amount) FROM billing_bill "
        "WHERE status='paid' AND bill_date >= '2026-01-01'"
    ),
    "billing_invoicecoline": (
        "SELECT SUM(amount) AS revenue, SUM(unit_cost * quantity) AS cost "
        "FROM billing_invoicecoline WHERE invoice_id IN (...)"
    ),
    "billing_invoicepayment": (
        "SELECT invoice_id, SUM(amount) AS total_paid "
        "FROM billing_invoicepayment GROUP BY invoice_id"
    ),
    "project_timetracker": (
        "SELECT user_id, "
        "EXTRACT(EPOCH FROM SUM(total_duration))/3600 AS hours_logged "
        "FROM project_timetracker GROUP BY user_id"
    ),
    "client_order": (
        "SELECT client_id, COUNT(*) AS order_count "
        "FROM client_order WHERE status='delivered' GROUP BY client_id"
    ),
    "purchase_order_order": (
        "SELECT vendor_id, AVG(EXTRACT(EPOCH FROM (delivered_at - placed_at))/86400) AS avg_lead_days "
        "FROM purchase_order_order WHERE delivered_at IS NOT NULL GROUP BY vendor_id"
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
            response = _haiku.invoke([
                SystemMessage(content=_AI_DESCRIPTION_SYSTEM),
                HumanMessage(content=prompt),
            ])
            return response.content.strip()
        except Exception as exc:
            logger.warning(
                "Haiku description generation failed for %s: %s",
                table["table"], exc,
            )
            return table["verbose_name"]
