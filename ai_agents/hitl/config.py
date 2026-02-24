"""
HITL Configuration

Defines which tools require human approval before execution,
and the editable field schemas for approval forms.

To add a tool that needs approval:
1. Add the tool name to TOOLS_REQUIRE_APPROVAL
2. Optionally add to TOOLS_ALWAYS_APPROVE if it should never need approval
3. Add a TOOL_FIELD_SCHEMAS entry to define editable/read-only fields

That's it - the HITLManager will handle the rest.
"""

# Tools that ALWAYS require user approval before execution
TOOLS_REQUIRE_APPROVAL = [
    # Project operations
    "create_project",
    "update_project_status",
    "cancel_project",
    "update_project_code",

    # Task operations
    "create_task",
    "update_task",
    "update_task_status",
    "delete_task",
    "assign_task",

    # Order operations
    "create_sales_order",
    "add_order_item",
    "update_order_status",
    "update_order",
    "cancel_order",
    "send_invoice",

    # Inventory operations
    "update_inventory",
    "create_product",

    # Client operations
    "create_client",
    "update_client",

    # Email write operations
    "link_sender_to_client",
    "link_sender_to_project",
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
    "search_projects",
    "search_project_by_code",
    "get_project_details_by_id",
    "get_project_stats",
    "get_client_projects",
    "search_tasks",
    "get_tasks_by_project",
    "get_task_stats",
    "get_pending_tasks",
    "get_overdue_tasks",
    "search_clients",
    "get_client_details",
    "get_client_orders",
    "get_client_stats",
    "search_orders",
    "smart_search",
    "get_order_details",
    "get_order_stats",

    # Timer operations - low risk
    "start_timer",
    "stop_timer",

    # Email read operations
    "search_emails",
    "get_email_detail",
    "get_email_thread",
    "search_email_attachments",
    "get_emails_by_project",
    "get_emails_by_client",
    "get_attachment_content",
    "get_recent_emails",
    "prepare_project_from_email",
    "remember_preference",
]


# ---------------------------------------------------------------------------
# Editable Field Schemas for Approval Forms
# ---------------------------------------------------------------------------
# Each tool that requires approval can define which fields the user can edit
# before approving, and which are read-only (shown but not changeable).
#
# Field types: "text", "textarea", "number", "select", "date"
# ---------------------------------------------------------------------------

TOOL_FIELD_SCHEMAS = {
    "create_task": {
        "editable": {
            "name": {
                "type": "text",
                "required": True,
                "label": "Task Name",
            },
            "description": {
                "type": "textarea",
                "required": False,
                "label": "Description",
            },
            "priority": {
                "type": "select",
                "required": True,
                "label": "Priority",
                "options": [
                    {"value": 1, "label": "1 - Highest"},
                    {"value": 2, "label": "2 - High"},
                    {"value": 3, "label": "3 - Medium"},
                    {"value": 4, "label": "4 - Low"},
                    {"value": 5, "label": "5 - Lowest"},
                ],
            },
            "due_at": {
                "type": "date",
                "required": False,
                "label": "Due Date",
            },
            "role": {
                "type": "select",
                "required": False,
                "label": "Assign to Role",
                "options": [
                    {"value": "", "label": "Unassigned"},
                    {"value": "Designer", "label": "Designer"},
                    {"value": "Project Manager", "label": "Project Manager"},
                    {"value": "Production Lead", "label": "Production Lead"},
                ],
            },
        },
        "read_only": ["project_id", "parent_task_id", "depends_on_task_id", "status"],
    },

    "update_task": {
        "editable": {
            "name": {
                "type": "text",
                "required": False,
                "label": "Task Name",
            },
            "description": {
                "type": "textarea",
                "required": False,
                "label": "Description",
            },
            "priority": {
                "type": "select",
                "required": False,
                "label": "Priority",
                "options": [
                    {"value": 1, "label": "1 - Highest"},
                    {"value": 2, "label": "2 - High"},
                    {"value": 3, "label": "3 - Medium"},
                    {"value": 4, "label": "4 - Low"},
                    {"value": 5, "label": "5 - Lowest"},
                ],
            },
            "due_at": {
                "type": "date",
                "required": False,
                "label": "Due Date",
            },
        },
        "read_only": ["task_id"],
    },

    "update_task_status": {
        "editable": {
            "new_status": {
                "type": "select",
                "required": True,
                "label": "New Status",
                "options": [
                    {"value": "awaiting_approval", "label": "Awaiting Approval"},
                    {"value": "pending", "label": "Pending"},
                    {"value": "in_progress", "label": "In Progress"},
                    {"value": "paused", "label": "Paused"},
                    {"value": "completed", "label": "Completed"},
                    {"value": "cancelled", "label": "Cancelled"},
                ],
            },
            "reason": {
                "type": "textarea",
                "required": False,
                "label": "Reason",
            },
        },
        "read_only": ["task_id"],
    },

    "create_sales_order": {
        "editable": {
            "extraction_summary": {
                "type": "textarea",
                "required": False,
                "label": "Order Summary",
            },
            "ai_confidence": {
                "type": "select",
                "required": False,
                "label": "AI Confidence",
                "options": [
                    {"value": "high", "label": "High"},
                    {"value": "medium", "label": "Medium"},
                    {"value": "low", "label": "Low"},
                ],
            },
        },
        "read_only": ["client_id", "project_id", "source_email_id"],
    },

    "add_order_item": {
        "editable": {
            "quantity": {
                "type": "number",
                "required": True,
                "label": "Quantity",
            },
        },
        "read_only": ["order_id", "product_id", "email_mention"],
    },

    "update_client": {
        "editable": {
            "name": {
                "type": "text",
                "required": False,
                "label": "Client Name",
            },
            "phone": {
                "type": "text",
                "required": False,
                "label": "Phone",
            },
            "address": {
                "type": "textarea",
                "required": False,
                "label": "Address",
            },
            "company_name": {
                "type": "text",
                "required": False,
                "label": "Company Name",
            },
            "website": {
                "type": "text",
                "required": False,
                "label": "Website",
            },
        },
        "read_only": ["client_id"],
    },

    "update_project_status": {
        "editable": {
            "new_status": {
                "type": "select",
                "required": True,
                "label": "New Status",
                "options": [
                    {"value": "pending", "label": "Awaiting LFB Approval"},
                    {"value": "owner_approved", "label": "Approved by LFB"},
                    {"value": "in_progress", "label": "In Progress"},
                    {"value": "on_hold", "label": "On Hold"},
                    {"value": "review", "label": "Awaiting Client Review"},
                    {"value": "revision", "label": "Revisions Required"},
                    {"value": "approved", "label": "Approved by Client"},
                    {"value": "completed", "label": "Completed"},
                    {"value": "cancelled", "label": "Cancelled"},
                    {"value": "archived", "label": "Archived"},
                ],
            },
            "reason": {
                "type": "textarea",
                "required": False,
                "label": "Reason for Status Change",
            },
        },
        "read_only": ["project_id"],
    },

    "update_project_code": {
        "editable": {
            "code": {
                "type": "text",
                "required": True,
                "label": "Project Code",
            },
        },
        "read_only": ["project_id"],
    },

    "update_order_status": {
        "editable": {
            "new_status": {
                "type": "select",
                "required": True,
                "label": "New Status",
                "options": [
                    {"value": "pending", "label": "Pending"},
                    {"value": "confirmed", "label": "Confirmed"},
                    {"value": "in_progress", "label": "In Progress"},
                    {"value": "in_delivery", "label": "In Delivery"},
                    {"value": "delivered", "label": "Delivered"},
                    {"value": "billed", "label": "Billed"},
                    {"value": "paid", "label": "Paid"},
                    {"value": "cancelled", "label": "Cancelled"},
                ],
            },
            "notes": {
                "type": "textarea",
                "required": False,
                "label": "Notes",
            },
        },
        "read_only": ["order_id"],
    },
}


# Full config dict for extensibility
HITL_CONFIG = {
    "require_approval": TOOLS_REQUIRE_APPROVAL,
    "auto_approve": TOOLS_AUTO_APPROVE,
    "field_schemas": TOOL_FIELD_SCHEMAS,
}


def requires_approval(tool_name: str, tool_args: dict = None) -> bool:
    """
    Check if a tool requires human approval.

    Args:
        tool_name: Name of the tool (e.g., "create_task")
        tool_args: Optional tool arguments (used for conditional approval)

    Returns:
        True if approval is required
    """
    # Normalize tool name (remove "Tool" suffix, convert to snake_case)
    normalized = tool_name.lower()
    if normalized.endswith("tool"):
        normalized = normalized[:-4]

    # Check explicit lists first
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
