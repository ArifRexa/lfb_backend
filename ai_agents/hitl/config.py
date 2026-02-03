"""
HITL Configuration

Defines which tools require human approval before execution.

To add a tool that needs approval:
1. Add the tool name to TOOLS_REQUIRE_APPROVAL
2. Optionally add to TOOLS_ALWAYS_APPROVE if it should never need approval

That's it - the HITLManager will handle the rest.
"""

# Tools that ALWAYS require user approval before execution
TOOLS_REQUIRE_APPROVAL = [
    # Project operations
    "create_project",
    "update_project_status",
    "cancel_project",

    # Task operations
    "create_task",
    "update_task",
    "delete_task",
    "assign_task",

    # Order operations
    "create_sales_order",
    "update_order",
    "cancel_order",
    "send_invoice",

    # Inventory operations
    "update_inventory",
    "create_product",

    # Client operations
    "create_client",
    "update_client",
]

# Tools that NEVER require approval (read-only operations)
TOOLS_AUTO_APPROVE = [
    # Read operations - always safe
    "get_work_types",
    "get_merch_items",
    "get_decoration_methods",
    "get_delivery_methods",
    "get_project_details",
    "get_active_projects",
    "get_project_tasks",
    "get_task_details",
    "search_products",

    # Timer operations - low risk
    "start_timer",
    "stop_timer",
]


# Full config dict for extensibility
HITL_CONFIG = {
    "require_approval": TOOLS_REQUIRE_APPROVAL,
    "auto_approve": TOOLS_AUTO_APPROVE,
}


def requires_approval(tool_name: str) -> bool:
    """
    Check if a tool requires human approval.

    Args:
        tool_name: Name of the tool (e.g., "create_task")

    Returns:
        True if approval is required
    """
    # Normalize tool name (remove "Tool" suffix, convert to snake_case)
    normalized = tool_name.lower()
    if normalized.endswith("tool"):
        normalized = normalized[:-4]

    # Check explicit lists
    if normalized in TOOLS_AUTO_APPROVE:
        return False

    if normalized in TOOLS_REQUIRE_APPROVAL:
        return True

    # Default: require approval for write operations (safer)
    write_prefixes = ["create", "update", "delete", "cancel", "send", "assign"]
    for prefix in write_prefixes:
        if normalized.startswith(prefix):
            return True

    return False
