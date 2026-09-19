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
    # Opportunity write operations
    "create_opportunity",
    "create_opportunity_from_conversation",
    "update_opportunity",
    "convert_opportunity_to_proposal",
    "convert_opportunity_to_project",
    # Proposal write operations
    "create_standalone_proposal",
    "create_proposal_version",
    "duplicate_proposal",
    "route_proposal_for_review",
    "advance_proposal_status",
    "approve_proposal",
    "reject_proposal",
    "push_proposal_to_qwilr",
    "repush_proposal_to_qwilr",
    "link_fireflies_transcript_to_proposal",
    "mark_proposal_followed_up",
    # Purchase Order write operations
    "create_purchase_order",
    "update_purchase_order",
    "update_purchase_order_status",
    "receive_shipment_po",
    "add_vendor_service_to_po",
    "create_vendor",
    # Customer Order ↔ Task linking
    "update_task_customer_order",
    "create_task_from_customer_order",
    # Inventory write operations
    "create_stock_movement",
    # Handoff write operations
    "create_handoff_checklist",
    "complete_handoff",
    # Email action write operations
    "create_task_from_email",
    "create_project_from_email",
    # Slack write operations
    "send_slack_message",
    # Badge write operations
    "create_badge",
    "resolve_badge",
    "apply_badge_option",
    # Project/Task extension write operations
    "update_project_hourly_rate",
    "add_project_assignee",
    "remove_project_assignee",
    "update_project_billing_config",
    "create_project_proposal",
    "add_project_merch_item",
    "update_task_production_stage",
    "update_task_purchase_order",
    "update_task_shipment",
    "update_task_billing",
    "update_task_section",
    "update_task_is_billable",
    "update_task_is_timer_billable",
    # Inventory extension write operations
    "create_inventory_product",
    "create_inventory_product_with_stock",
    "update_product",
    "add_variant_to_product",
    "update_product_pricing",
    "update_product_reorder_threshold",
    "update_product_is_active",
    "create_inventory_location",
    "update_location_is_active",
    "update_location_ordering",
    # Badge extension write operations
    "escalate_badge",
    "resolve_badges_bulk",
    "reassign_badge_owner",
    # Onboarding (WF16) write operations
    "complete_onboarding_step",
    # Conversational task planner (per-task HITL approval)
    "commit_next_draft_task",
    "skip_draft_task",
    # Shipment write operations
    "create_shipment",
    "update_shipment",
    # Address write operations
    "create_address",
    "update_address",
    # Client portal write operations
    "client_approve_quote",
    "client_approve_proposal",
    "request_revision",
    # Write tools whose verb prefix isn't in WRITE_PREFIXES — listed explicitly.
    "flag_for_teammate",        # creates a routed flag/notification
    "flag_for_account_team",    # staff: in-app Notification to LFB account team
    "invite_teammate",          # creates a CLIENT User + invite
    "refresh_fireflies_meeting", # refetches and UPDATES the local record
    "request_quote_revision",   # mutates a sent quote
    # NOTE: reorder_past_order is in CONDITIONAL_APPROVAL (inspect=read,
    # commit=write), so it is intentionally NOT listed here.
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
    "search_team_members",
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
    # Opportunity read operations
    "search_opportunities",
    "get_opportunity_details",
    "qualify_opportunity",
    # Proposal read operations
    "get_proposal_details",
    "compare_proposal_versions",
    "check_proposal_readiness",
    "get_pricing_references",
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
    # Purchase Order read operations
    "search_purchase_orders",
    "get_purchase_order_details",
    "prepopulate_purchase_order",
    "suggest_vendor_type_and_list",
    "search_vendors",
    "get_vendor_details",
    "get_vendor_service_pricing",
    "search_products",
    # Customer Order ↔ Task read operations
    "get_customer_order_task",
    # Inventory read operations
    "search_inventory_products",
    "get_inventory_product_details",
    "get_inventory_summary",
    "get_low_stock_products",
    "get_stock_movements",
    "search_inventory_locations",
    # Billing read operations
    "search_invoices",
    "get_invoice_details",
    "get_billable_projects",
    "search_payable_bills",
    "get_invoice_payments",
    "get_billing_summary",
    # Handoff read operations
    "check_handoff_readiness",
    "get_handoff_history",
    # Shipment read operations
    "search_shipments",
    "get_shipment_details",
    "get_delayed_shipments",
    "get_shipment_summary",
    "resolve_shipment_context",
    # Address read operations
    "search_addresses",
    "get_address_details",
    # Dashboard read operations
    "get_attention_items",
    "get_weekly_risk",
    "get_today_changes",
    "get_personal_summary",
    "get_logged_hours",
    # Data hygiene read operations
    "detect_duplicates",
    "missing_data_audit",
    "stale_record_review",
    # Email analysis read operations
    "classify_email_intent",
    "extract_action_items",
    "summarize_email_thread",
    "get_unprocessed_emails",
    "suggest_email_response",
    # Slack read operations
    "search_slack_messages",
    "get_slack_channels",
    "get_project_slack_channel",
    "get_slack_messages",
    # Badge read operations
    "get_badges",
    "get_badge_count",
    # Project/Task extension read operations
    "get_production_stage_by_purchase_order",
    # Conversational task planner (read + setup; commit/skip are HITL-gated)
    "prepare_task_plan",
    "set_task_plan_tasks",
    "get_task_plan_status",
    # Badge extension read operations
    "get_blocking_badges",
    "get_bravo_help_badges",
    # Task routing read operations (K5)
    "check_team_availability",
    # Client portal read operations
    "get_client_inventory",
    "get_task_progress",
    "get_recent_activity",
    "export_project_summary",
    # Read/analysis tools whose verb prefix isn't in READ_PREFIXES — listed
    # explicitly so the fail-closed default doesn't force needless approvals.
    "browse_lfb_portfolio",          # browses portfolio, no writes
    "digest_scope_from_email",       # AI scope extraction, read-only
    "digest_scope_from_fireflies",   # AI scope extraction, read-only
    "draft_proposal_followup",       # returns draft text, does not send
    "generate_proposal_sections",    # returns proposal text, no persist
    "price_design_dev_proposal",     # pricing calculation, no persist
    "price_merchandise_proposal",    # pricing calculation, no persist
    "toggle_task_timer",             # timer start/stop/status (low-risk, like start_timer)
    # Knowledge-vault reads
    "vault_search",
    "vault_read_note",
    "vault_list_by_tag",
    "vault_backlinks",
    # Interactive UI presenter — renders a choice/confirmation/form card. No
    # DB writes; the user's actual choice comes back as a normal message.
    "present_interactive",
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
    "create_opportunity": {
        "editable": {
            "title": {"type": "text", "required": True, "label": "Opportunity Title"},
            "opportunity_type": {
                "type": "select",
                "required": False,
                "label": "Type",
                "options": [
                    {"value": "merchandise", "label": "Merchandise"},
                    {"value": "design", "label": "Design"},
                    {"value": "print", "label": "Print"},
                    {"value": "branding", "label": "Branding"},
                    {"value": "website", "label": "Website"},
                    {"value": "photography", "label": "Photography"},
                    {"value": "other", "label": "Other"},
                ],
            },
            "scope_summary": {"type": "textarea", "required": False, "label": "Scope Summary"},
            "estimated_budget": {"type": "number", "required": False, "label": "Estimated Budget ($)"},
            "target_date": {"type": "date", "required": False, "label": "Target Date"},
            "urgency": {
                "type": "select",
                "required": False,
                "label": "Urgency",
                "options": [
                    {"value": "low", "label": "Low"},
                    {"value": "normal", "label": "Normal"},
                    {"value": "high", "label": "High"},
                    {"value": "urgent", "label": "Urgent"},
                ],
            },
            "source": {"type": "text", "required": False, "label": "Source (referral, email, etc.)"},
            "notes": {"type": "textarea", "required": False, "label": "Internal Notes"},
        },
        "read_only": ["client_id"],
    },
    "create_opportunity_from_conversation": {
        "editable": {
            "title": {"type": "text", "required": True, "label": "Opportunity Title"},
            "opportunity_type": {
                "type": "select",
                "required": False,
                "label": "Type",
                "options": [
                    {"value": "merchandise", "label": "Merchandise"},
                    {"value": "design", "label": "Design"},
                    {"value": "production", "label": "Production"},
                    {"value": "restock", "label": "Restock"},
                    {"value": "print", "label": "Print"},
                    {"value": "branding", "label": "Branding"},
                    {"value": "website", "label": "Website"},
                    {"value": "photography", "label": "Photography"},
                    {"value": "other", "label": "Other"},
                ],
            },
            "scope_summary": {"type": "textarea", "required": False, "label": "Scope Summary"},
            "vertical": {"type": "text", "required": False, "label": "Vertical"},
            "urgency": {
                "type": "select",
                "required": False,
                "label": "Urgency",
                "options": [
                    {"value": "low", "label": "Low"},
                    {"value": "normal", "label": "Normal"},
                    {"value": "high", "label": "High"},
                    {"value": "urgent", "label": "Urgent"},
                ],
            },
            "notes": {"type": "textarea", "required": False, "label": "Internal Notes"},
        },
        "read_only": ["client_id", "conversation_text", "intake_answers"],
    },
    "update_opportunity": {
        "editable": {
            "status": {
                "type": "select",
                "required": False,
                "label": "Status",
                "options": [
                    {"value": "new", "label": "New"},
                    {"value": "qualified", "label": "Qualified"},
                    {"value": "proposal_requested", "label": "Proposal Requested"},
                    {"value": "converted", "label": "Converted"},
                    {"value": "lost", "label": "Lost"},
                    {"value": "archived", "label": "Archived"},
                ],
            },
            "scope_summary": {"type": "textarea", "required": False, "label": "Scope Summary"},
            "estimated_budget": {"type": "number", "required": False, "label": "Estimated Budget ($)"},
            "target_date": {"type": "date", "required": False, "label": "Target Date"},
            "notes": {"type": "textarea", "required": False, "label": "Notes"},
        },
        "read_only": ["opportunity_id"],
    },
    "create_proposal_version": {
        "editable": {
            "change_summary": {"type": "textarea", "required": True, "label": "What Changed"},
            "change_reason": {"type": "text", "required": False, "label": "Why It Changed"},
            "est_price": {"type": "number", "required": False, "label": "Estimated Price ($)"},
            "est_delivery_date": {"type": "date", "required": False, "label": "Estimated Delivery Date"},
            "scope_notes": {"type": "textarea", "required": False, "label": "Scope Notes"},
            "proposal_title": {"type": "text", "required": False, "label": "Proposal Title"},
            "approach": {"type": "textarea", "required": False, "label": "Approach / Methodology"},
            "timeline_summary": {"type": "textarea", "required": False, "label": "Timeline Summary"},
            "terms": {"type": "textarea", "required": False, "label": "Terms & Conditions"},
        },
        "read_only": ["proposal_id"],
    },
    "approve_proposal": {
        "editable": {
            "notes": {"type": "textarea", "required": False, "label": "Approval Notes"},
        },
        "read_only": ["proposal_id"],
    },
    "reject_proposal": {
        "editable": {
            "reason": {"type": "textarea", "required": True, "label": "Rejection Reason"},
        },
        "read_only": ["proposal_id"],
    },
    "route_proposal_for_review": {
        "editable": {
            "notes": {"type": "textarea", "required": False, "label": "Notes for Reviewers"},
            "due_date": {"type": "date", "required": False, "label": "Review Deadline"},
        },
        "read_only": ["proposal_id", "review_teams"],
    },
    "create_purchase_order": {
        "editable": {
            "order_date": {"type": "date", "required": True, "label": "Order Date"},
            "due_date": {"type": "date", "required": False, "label": "Expected Delivery"},
            "ship_via": {"type": "text", "required": False, "label": "Ship Via (Carrier)"},
            "unit_cost_override": {"type": "number", "required": False, "label": "Unit Cost (all items, $)"},
            "shipping_cost": {"type": "number", "required": False, "label": "Shipping Cost ($)"},
            "tax_amount": {"type": "number", "required": False, "label": "Tax Amount ($)"},
            "attn_to": {"type": "text", "required": False, "label": "Attention To"},
            "message_to_vendor": {"type": "textarea", "required": False, "label": "Message to Vendor"},
        },
        "read_only": ["vendor_id", "task_id"],
    },
    "update_purchase_order": {
        "editable": {
            "due_date": {"type": "date", "required": False, "label": "Expected Delivery"},
            "ship_via": {"type": "text", "required": False, "label": "Ship Via (Carrier)"},
            "tracking_number": {"type": "text", "required": False, "label": "Tracking Number"},
            "shipping_cost": {"type": "number", "required": False, "label": "Shipping Cost ($)"},
            "tax_amount": {"type": "number", "required": False, "label": "Tax Amount ($)"},
            "attn_to": {"type": "text", "required": False, "label": "Attention To"},
            "message_to_vendor": {"type": "textarea", "required": False, "label": "Message to Vendor"},
            "status_description": {"type": "textarea", "required": False, "label": "Status Notes"},
        },
        "read_only": ["po_id"],
    },
    "receive_shipment_po": {
        "editable": {
            "items_received": {"type": "json", "required": True, "label": "Items Received"},
        },
        "read_only": ["po_id"],
    },
    "add_vendor_service_to_po": {
        "editable": {
            "rate": {"type": "number", "required": True, "label": "Rate (per unit)"},
            "quantity": {"type": "number", "required": True, "label": "Quantity"},
            "description": {"type": "textarea", "required": False, "label": "Description / Notes"},
        },
        "read_only": ["po_id", "vendor_service_id", "project_id"],
    },
    "update_task_customer_order": {
        "editable": {
            "customer_order_id": {"type": "number", "required": False, "label": "Customer Order ID (null to unlink)"},
        },
        "read_only": ["task_id"],
    },
    "create_task_from_customer_order": {
        "editable": {
            "task_name": {"type": "text", "required": False, "label": "Task Name (auto-generated if blank)"},
            "priority": {
                "type": "select",
                "required": False,
                "label": "Priority",
                "options": [
                    {"value": 1, "label": "Highest"},
                    {"value": 2, "label": "High"},
                    {"value": 3, "label": "Normal"},
                    {"value": 4, "label": "Low"},
                    {"value": 5, "label": "Lowest"},
                ],
            },
            "due_at": {"type": "date", "required": False, "label": "Due Date"},
        },
        "read_only": ["order_id"],
    },
    "update_purchase_order_status": {
        "editable": {
            "new_status": {
                "type": "select",
                "required": True,
                "label": "New Status",
                "options": [
                    {"value": "pending", "label": "Pending"},
                    {"value": "placed", "label": "Placed"},
                    {"value": "accepted", "label": "Accepted"},
                    {"value": "in_transit", "label": "In Transit"},
                    {"value": "out_for_delivery", "label": "Out for Delivery"},
                    {"value": "delivered", "label": "Delivered"},
                    {"value": "returned", "label": "Returned"},
                ],
            },
            "tracking_number": {"type": "text", "required": False, "label": "Tracking Number"},
            "status_description": {"type": "textarea", "required": False, "label": "Status Notes"},
        },
        "read_only": ["po_id"],
    },
    "create_vendor": {
        "editable": {
            "name": {"type": "text", "required": True, "label": "Vendor Name"},
            "vendor_type": {
                "type": "select",
                "required": True,
                "label": "Vendor Type",
                "options": [
                    {"value": "product", "label": "Product"},
                    {"value": "service", "label": "Service"},
                    {"value": "other", "label": "Other"},
                ],
            },
            "email": {"type": "text", "required": False, "label": "Email"},
            "phone_number": {"type": "text", "required": False, "label": "Phone"},
            "website": {"type": "text", "required": False, "label": "Website"},
            "notes": {"type": "textarea", "required": False, "label": "Notes"},
        },
        "read_only": [],
    },
    "create_stock_movement": {
        "editable": {
            "quantity_delta": {"type": "number", "required": True, "label": "Quantity Change"},
            "movement_type": {
                "type": "select",
                "required": True,
                "label": "Movement Type",
                "options": [
                    {"value": "adjustment", "label": "Adjustment"},
                    {"value": "shipment_in", "label": "Shipment In"},
                    {"value": "shipment_out", "label": "Shipment Out"},
                ],
            },
            "note": {"type": "textarea", "required": False, "label": "Note / Reason"},
        },
        "read_only": ["product_id", "location_id"],
    },
    "create_badge": {
        "editable": {
            "badge_type": {
                "type": "select",
                "required": True,
                "label": "Badge Type",
                "options": [
                    {"value": "blocking", "label": "Blocking"},
                    {"value": "warning", "label": "Warning"},
                    {"value": "info", "label": "Info"},
                    {"value": "bravo", "label": "Bravo Can Help"},
                ],
            },
            "description": {"type": "textarea", "required": True, "label": "Description"},
        },
        "read_only": ["object_type", "object_id", "owner_id", "rule_key"],
    },
    "resolve_badge": {
        "editable": {
            "resolution_note": {"type": "textarea", "required": False, "label": "Resolution Note"},
        },
        "read_only": ["badge_id"],
    },
    "apply_badge_option": {
        # The args dict is option-specific (co_id, po_id, date, reason, days,
        # etc.) so it's shown as a raw JSON editor. The real schema lives on
        # the badge itself under resolution_options.args_schema.
        "editable": {
            "option_key": {
                "type": "text",
                "required": True,
                "label": "Option Key",
            },
            "args": {
                "type": "json",
                "required": False,
                "label": "Option Arguments",
            },
        },
        "read_only": ["badge_id"],
    },
    # -- Project / Task extension schemas --
    "update_project_hourly_rate": {
        "editable": {
            "hourly_rate": {"type": "number", "required": True, "label": "Hourly Rate ($)"},
        },
        "read_only": ["project_id"],
    },
    "add_project_assignee": {
        "editable": {},
        "read_only": ["project_id", "user_id"],
    },
    "remove_project_assignee": {
        "editable": {},
        "read_only": ["project_id", "user_id"],
    },
    "update_project_billing_config": {
        "editable": {
            "billing_type": {
                "type": "select",
                "required": False,
                "label": "Billing Type",
                "options": [
                    {"value": "hourly", "label": "Hourly"},
                    {"value": "flat", "label": "Flat"},
                    {"value": "retainer", "label": "Retainer"},
                    {"value": "project", "label": "Project"},
                    {"value": "", "label": "(unset)"},
                ],
            },
            "billing_amount": {"type": "number", "required": False, "label": "Billing Amount ($)"},
            "billing_cycle_day": {"type": "number", "required": False, "label": "Billing Day (1-28)"},
        },
        "read_only": ["project_id"],
    },
    "create_project_proposal": {
        "editable": {
            "est_price": {"type": "number", "required": True, "label": "Estimated Price ($)"},
            "est_delivery_date": {"type": "date", "required": False, "label": "Estimated Delivery Date"},
            "num_allowed_task_revisions": {"type": "number", "required": False, "label": "Allowed Task Revisions"},
            "url": {"type": "text", "required": True, "label": "Proposal URL"},
        },
        "read_only": ["project_id"],
    },
    "add_project_merch_item": {
        "editable": {
            "brand": {"type": "text", "required": False, "label": "Brand"},
            "sizes": {"type": "textarea", "required": False, "label": "Sizes Breakdown"},
        },
        "read_only": ["project_id", "merch_item_id", "decoration_method_id"],
    },
    "update_task_production_stage": {
        "editable": {
            "production_stage": {
                "type": "select",
                "required": True,
                "label": "Production Stage",
                "options": [
                    {"value": "not_started", "label": "Not Started"},
                    {"value": "out_for_vendor_quote", "label": "Out for Vendor Quote"},
                    {"value": "in_design", "label": "In Design"},
                    {"value": "awaiting_client_review", "label": "Awaiting Client Review"},
                    {"value": "in_production", "label": "In Progress Production"},
                    {"value": "complete_in_hands", "label": "Complete / In Hands"},
                    {"value": "ready_to_bill", "label": "Ready to Bill"},
                    {"value": "billed", "label": "Billed"},
                ],
            },
        },
        "read_only": ["task_id"],
    },
    "update_task_purchase_order": {
        "editable": {},
        "read_only": ["task_id", "purchase_order_id"],
    },
    "update_task_shipment": {
        "editable": {},
        "read_only": ["task_id", "shipment_id"],
    },
    "update_task_billing": {
        "editable": {},
        "read_only": ["task_id", "billing_id"],
    },
    "update_task_section": {
        "editable": {},
        "read_only": ["task_id", "section_id"],
    },
    "update_task_is_billable": {
        "editable": {
            "is_billable": {
                "type": "select",
                "required": True,
                "label": "Is Billable",
                "options": [
                    {"value": True, "label": "Yes"},
                    {"value": False, "label": "No"},
                ],
            },
        },
        "read_only": ["task_id"],
    },
    "update_task_is_timer_billable": {
        "editable": {
            "is_timer_billable": {
                "type": "select",
                "required": True,
                "label": "Is Timer Billable",
                "options": [
                    {"value": True, "label": "Yes"},
                    {"value": False, "label": "No"},
                ],
            },
        },
        "read_only": ["task_id"],
    },
    # -- Inventory extension schemas --
    "create_inventory_product": {
        "editable": {
            "name": {"type": "text", "required": True, "label": "Product Name"},
            "sku": {"type": "text", "required": False, "label": "SKU"},
            "category": {"type": "text", "required": False, "label": "Category"},
            "brand": {"type": "text", "required": False, "label": "Brand"},
            "unit_cost": {"type": "number", "required": False, "label": "Unit Cost ($)"},
            "unit_price": {"type": "number", "required": False, "label": "Unit Price ($)"},
            "alert_on_quantity": {"type": "number", "required": False, "label": "Low-Stock Alert Qty"},
        },
        "read_only": ["client_id", "parent_id", "supplier_id"],
    },
    "create_inventory_product_with_stock": {
        "editable": {
            "name": {"type": "text", "required": True, "label": "Product Name"},
            "sku": {"type": "text", "required": False, "label": "SKU"},
            "category": {"type": "text", "required": False, "label": "Category"},
            "brand": {"type": "text", "required": False, "label": "Brand"},
            "unit_cost": {"type": "number", "required": False, "label": "Unit Cost ($)"},
            "unit_price": {"type": "number", "required": False, "label": "Unit Price ($)"},
            "alert_on_quantity": {"type": "number", "required": False, "label": "Low-Stock Alert Qty"},
            "variants": {"type": "json", "required": False, "label": "Variants (JSON)"},
        },
        "read_only": ["client_id", "supplier_id"],
    },
    "update_product": {
        "editable": {
            "name": {"type": "text", "required": False, "label": "Product Name"},
            "sku": {"type": "text", "required": False, "label": "SKU"},
            "category": {"type": "text", "required": False, "label": "Category"},
            "brand": {"type": "text", "required": False, "label": "Brand"},
            "additional_info": {"type": "json", "required": False, "label": "Additional Info (JSON)"},
            "storefront_url": {"type": "text", "required": False, "label": "Storefront URL"},
        },
        "read_only": ["product_id", "supplier_id"],
    },
    "add_variant_to_product": {
        "editable": {
            "name": {"type": "text", "required": True, "label": "Variant Name"},
            "sku": {"type": "text", "required": False, "label": "SKU"},
            "unit_cost": {"type": "number", "required": False, "label": "Unit Cost ($)"},
            "unit_price": {"type": "number", "required": False, "label": "Unit Price ($)"},
            "colors": {"type": "json", "required": False, "label": "Colors (JSON)"},
            "quantity_delta": {"type": "number", "required": False, "label": "Initial Stock Qty"},
        },
        "read_only": ["parent_product_id", "location_id"],
    },
    "update_product_pricing": {
        "editable": {
            "unit_cost": {"type": "number", "required": False, "label": "Unit Cost ($)"},
            "unit_price": {"type": "number", "required": False, "label": "Unit Price ($)"},
        },
        "read_only": ["product_id"],
    },
    "update_product_reorder_threshold": {
        "editable": {
            "alert_on_quantity": {"type": "number", "required": False, "label": "Low-Stock Alert Qty"},
        },
        "read_only": ["product_id"],
    },
    "update_product_is_active": {
        "editable": {
            "is_active": {
                "type": "select",
                "required": True,
                "label": "Is Active",
                "options": [
                    {"value": True, "label": "Active"},
                    {"value": False, "label": "Deactivated (soft-delete)"},
                ],
            },
        },
        "read_only": ["id"],
    },
    "create_inventory_location": {
        "editable": {
            "name": {"type": "text", "required": True, "label": "Location Name"},
            "ordering": {"type": "number", "required": False, "label": "Display Ordering"},
        },
        "read_only": [],
    },
    "update_location_is_active": {
        "editable": {
            "is_active": {
                "type": "select",
                "required": True,
                "label": "Is Active",
                "options": [
                    {"value": True, "label": "Active"},
                    {"value": False, "label": "Deactivated (soft-delete)"},
                ],
            },
        },
        "read_only": ["id"],
    },
    "update_location_ordering": {
        "editable": {
            "ordering": {"type": "number", "required": True, "label": "Display Ordering"},
        },
        "read_only": ["location_id"],
    },
    # -- Badge extension schemas --
    "escalate_badge": {
        "editable": {
            "reason": {"type": "textarea", "required": False, "label": "Escalation Reason"},
        },
        "read_only": ["badge_id", "escalate_to_user_id"],
    },
    "resolve_badges_bulk": {
        "editable": {
            "resolution_note": {"type": "textarea", "required": False, "label": "Resolution Note"},
        },
        "read_only": ["badge_ids"],
    },
    "reassign_badge_owner": {
        "editable": {},
        "read_only": ["badge_id", "new_owner_id"],
    },
    # -- Conversational task planner --
    # Mirrors create_task's editable surface so users see a familiar card
    # per draft task. project_id / parent / depends_on are derived from the
    # draft (not in args), so they don't appear here.
    "commit_next_draft_task": {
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
                    {"value": "Junior Designer", "label": "Junior Designer"},
                    {"value": "Project Manager", "label": "Project Manager"},
                    {"value": "Production Lead", "label": "Production Lead"},
                    {"value": "Junior Production", "label": "Junior Production"},
                    {"value": "Photographer", "label": "Photographer"},
                ],
            },
            "estimated_hours": {
                "type": "number",
                "required": False,
                "label": "Estimated Hours",
            },
            "task_type": {
                "type": "select",
                "required": False,
                "label": "Task Type",
                "options": [
                    {"value": "production", "label": "Production"},
                    {"value": "design", "label": "Design"},
                    {"value": "photography", "label": "Photography"},
                    {"value": "video_edit", "label": "Video Edit"},
                    {"value": "warehouse", "label": "Warehouse"},
                    {"value": "social_post", "label": "Social Post"},
                    {"value": "system", "label": "System"},
                ],
            },
            "complexity": {
                "type": "select",
                "required": False,
                "label": "Complexity",
                "options": [
                    {"value": "simple", "label": "Simple"},
                    {"value": "medium", "label": "Medium"},
                    {"value": "complex", "label": "Complex"},
                ],
            },
        },
        "read_only": ["draft_id", "draft_task_id"],
    },
    "skip_draft_task": {
        "editable": {
            "reason": {
                "type": "textarea",
                "required": False,
                "label": "Why skip this task? (optional)",
            },
        },
        "read_only": ["draft_id", "draft_task_id"],
    },
    # -- Shipment creation --
    "create_shipment": {
        "editable": {
            "items": {
                "type": "json",
                "required": True,
                "label": "Items to Ship — remove entries to exclude items",
            },
            "tracking_number": {
                "type": "text",
                "required": False,
                "label": "Tracking Number (leave blank — add when you Place the shipment)",
            },
            "ship_via": {
                "type": "text",
                "required": False,
                "label": "Carrier / Ship Via (e.g. FedEx, UPS, USPS)",
            },
        },
        "read_only": [
            "order_id", "client_id",
            "ship_to_address_id", "ship_from_address_id", "return_to_address_id",
        ],
    },
    # -- Shipment update --
    "update_shipment": {
        "editable": {
            "ship_via": {
                "type": "text",
                "required": False,
                "label": "Carrier / Ship Via (e.g. FedEx, UPS, USPS, DHL)",
            },
            "tracking_number": {
                "type": "text",
                "required": False,
                "label": "Tracking Number",
            },
            "status_description": {
                "type": "text",
                "required": False,
                "label": "Status Description / Notes",
            },
        },
        "read_only": ["shipment_id"],
    },
    # -- Slack message --
    "send_slack_message": {
        "editable": {
            "message": {
                "type": "textarea",
                "required": True,
                "label": "Message to Send",
            },
            "thread_ts": {
                "type": "text",
                "required": False,
                "label": "Reply to Thread (timestamp)",
            },
        },
        "read_only": ["project_id", "channel_id"],
    },
    # -- Address creation --
    "create_address": {
        "editable": {
            "name": {"type": "text", "required": False, "label": "Contact Name"},
            "address_line1": {"type": "text", "required": True, "label": "Street Address"},
            "address_line2": {"type": "text", "required": False, "label": "Suite / Floor"},
            "city": {"type": "text", "required": True, "label": "City"},
            "state": {"type": "text", "required": True, "label": "State"},
            "postal_code": {"type": "text", "required": True, "label": "ZIP / Postal Code"},
            "phone": {"type": "text", "required": False, "label": "Phone"},
            "is_shipping_address": {
                "type": "select",
                "required": False,
                "label": "Is Shipping Address",
                "options": [
                    {"value": True, "label": "Yes"},
                    {"value": False, "label": "No"},
                ],
            },
        },
        "read_only": ["user_id"],
    },
    # -- Address update --
    "update_address": {
        "editable": {
            "name": {"type": "text", "required": False, "label": "Contact Name"},
            "address_line1": {"type": "text", "required": False, "label": "Street Address"},
            "address_line2": {"type": "text", "required": False, "label": "Suite / Floor"},
            "city": {"type": "text", "required": False, "label": "City"},
            "state": {"type": "text", "required": False, "label": "State"},
            "postal_code": {"type": "text", "required": False, "label": "ZIP / Postal Code"},
            "phone": {"type": "text", "required": False, "label": "Phone"},
        },
        "read_only": ["address_id"],
    },
    # -- Client portal write operations --
    "client_approve_quote": {
        "editable": {
            "notes": {"type": "textarea", "required": False, "label": "Approval Notes"},
        },
        "read_only": ["quote_id"],
    },
    "client_approve_proposal": {
        "editable": {
            "notes": {"type": "textarea", "required": False, "label": "Approval Notes"},
        },
        "read_only": ["proposal_id"],
    },
    "request_revision": {
        "editable": {
            "revision_notes": {
                "type": "textarea",
                "required": True,
                "label": "What changes are needed?",
            },
        },
        "read_only": ["project_id"],
    },
    "flag_for_account_team": {
        "editable": {
            "reason": {
                "type": "textarea",
                "required": True,
                "label": "What to flag",
            },
        },
        "read_only": ["project_id"],
    },
}


# Full config dict for extensibility
HITL_CONFIG = {
    "require_approval": TOOLS_REQUIRE_APPROVAL,
    "auto_approve": TOOLS_AUTO_APPROVE,
    "field_schemas": TOOL_FIELD_SCHEMAS,
}


# Verb prefixes that unambiguously denote a READ/lookup tool. Used ONLY as a
# fallback for tools not present in either explicit list, so a brand-new read
# tool doesn't pop an approval card before someone lists it. Deliberately
# conservative: ambiguous verbs (resolve_*, apply_*, qualify_*, prepare_*) are
# NOT here because some are writes — those must be listed explicitly.
READ_PREFIXES = (
    "get_", "list_", "search_", "find_", "fetch_", "show_", "view_",
    "check_", "count_", "summarize_", "lookup_", "detect_", "audit_",
    "compare_", "read_",
)

# Verb prefixes that unambiguously denote a WRITE/mutation. Belt-and-suspenders
# alongside the fail-closed default below.
WRITE_PREFIXES = (
    "create_", "update_", "delete_", "cancel_", "send_", "assign_",
    "add_", "remove_", "edit_", "set_", "approve_", "reject_", "convert_",
    "push_", "pay_", "refund_", "void_", "issue_", "archive_", "merge_",
    "publish_", "submit_", "complete_", "escalate_", "resolve_", "apply_",
    "link_", "unlink_", "mark_", "duplicate_", "reassign_", "receive_",
    "advance_", "route_proposal", "repush_", "import_", "export_", "book_",
    "schedule_", "reset_", "request_revision", "client_approve",
)


# Tools whose write-ness depends on their ARGUMENTS, not just their name.
# Some tools are read-only in one mode and a mutation in another (e.g. an
# "inspect vs commit" tool). The predicate receives the call's tool_args and
# returns True only when THIS specific call actually mutates data.
#
# This is how HITL stays quiet while you're just looking, and only asks before
# the real write — instead of nagging on every call of a dual-mode tool.
CONDITIONAL_APPROVAL = {
    # reorder_past_order: confirm=False (default) is inspect-only (read);
    # confirm=True actually clones the project into a new order (write).
    "reorder_past_order": lambda args: bool((args or {}).get("confirm")),
}


def requires_approval(tool_name: str, tool_args: dict = None) -> bool:
    """
    Check if a tool requires human approval.

    Resolution order (the explicit lists are authoritative):
      1. routing/handoff signals  -> auto-approve (never a real mutation)
      2. CONDITIONAL_APPROVAL      -> ask the per-tool predicate (uses tool_args)
      3. TOOLS_AUTO_APPROVE        -> auto-approve
      4. TOOLS_REQUIRE_APPROVAL    -> require approval
      5. WRITE_PREFIXES match      -> require approval
      6. READ_PREFIXES match       -> auto-approve
      7. anything else             -> FAIL CLOSED (require approval) + WARN log,
         so an unlisted tool can never silently mutate data, and the log tells
         us to add it to one of the lists.

    Args:
        tool_name: Name of the tool (e.g., "create_task")
        tool_args: The call's arguments. Used for CONDITIONAL_APPROVAL tools.
            When omitted (e.g. the catalog computing a static is_write flag),
            a conditional tool defaults to REQUIRE — the safe assumption.

    Returns:
        True if approval is required
    """
    # Normalize tool name (remove "Tool" suffix, convert to snake_case)
    normalized = tool_name.lower()
    if normalized.endswith("tool"):
        normalized = normalized[:-4]

    # Handoff / routing tools are always auto-approved (read-only routing signals)
    if normalized == "route_to_agent" or normalized.startswith("handoff_to_"):
        return False

    # Argument-dependent tools: let the predicate decide for THIS call.
    if normalized in CONDITIONAL_APPROVAL:
        if tool_args is None:
            # No args context (static classification) — assume it writes.
            return True
        return bool(CONDITIONAL_APPROVAL[normalized](tool_args))

    # Explicit lists win.
    if normalized in TOOLS_AUTO_APPROVE:
        return False
    if normalized in TOOLS_REQUIRE_APPROVAL:
        return True

    # Heuristic: known write verbs require approval.
    if normalized.startswith(WRITE_PREFIXES):
        return True

    # Heuristic: known read verbs are safe to auto-run.
    if normalized.startswith(READ_PREFIXES):
        return False

    # Unknown verb — FAIL CLOSED. Better to ask than to silently mutate.
    import logging

    logging.getLogger(__name__).warning(
        "[hitl] tool '%s' is in neither approval list and matches no known "
        "read/write prefix — defaulting to REQUIRE approval. Add it to "
        "TOOLS_AUTO_APPROVE or TOOLS_REQUIRE_APPROVAL in hitl/config.py.",
        tool_name,
    )
    return True
