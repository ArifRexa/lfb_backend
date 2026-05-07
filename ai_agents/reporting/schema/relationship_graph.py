"""
FK adjacency map for all reporting tables.
Bidirectional: if A → B, both A and B list each other as neighbors.
Used by the agentic retriever to expand schema context to related tables.
"""

SCHEMA_RELATIONSHIP_GRAPH: dict[str, list[str]] = {
    "billing_bill": [
        "billing_invoicecoline",
        "billing_invoiceproductlineitem",
        "billing_invoicepayment",
        "client_order",
        "user_user",
        "project_project",
    ],
    "billing_invoicecoline": ["billing_bill", "client_order"],
    "billing_invoiceproductlineitem": ["billing_bill", "inventory_product"],
    "billing_invoicepayment": ["billing_bill"],
    "client_order": [
        "user_user",
        "project_project",
        "billing_bill",
        "client_orderitem",
        "project_task",
        "purchase_order_order",
    ],
    "client_orderitem": ["client_order", "inventory_product"],
    "purchase_order_order": [
        "purchase_order_vendor",
        "client_order",
        "purchase_order_orderitem",
    ],
    "purchase_order_orderitem": ["purchase_order_order", "inventory_product"],
    "purchase_order_vendor": ["purchase_order_order", "inventory_product"],
    "project_project": [
        "user_user",
        "project_task",
        "client_order",
        "billing_bill",
    ],
    "project_task": [
        "project_project",
        "user_user",
        "client_order",
        "purchase_order_order",
        "project_timetracker",
    ],
    "project_timetracker": ["user_user", "project_task"],
    "inventory_product": [
        "user_user",
        "purchase_order_vendor",
        "inventory_stockmovement",
        "inventory_inventorylocation",
    ],
    "inventory_stockmovement": ["inventory_product", "user_user"],
    "inventory_inventorylocation": ["inventory_product"],
    "user_user": [
        "project_project",
        "project_task",
        "project_timetracker",
        "client_order",
        "billing_bill",
        "inventory_product",
        "inventory_stockmovement",
    ],
}


def expand_with_neighbors(tables: list[str], depth: int = 1) -> set[str]:
    """Return input tables plus their direct FK neighbors (depth=1 only)."""
    expanded = set(tables)
    if depth < 1:
        return expanded
    for table in list(tables):
        for neighbor in SCHEMA_RELATIONSHIP_GRAPH.get(table, []):
            expanded.add(neighbor)
    return expanded
