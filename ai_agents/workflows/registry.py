"""
Workflow Registry — predefined workflow configs for guided workflows.

Each workflow config defines:
- Trigger phrases for intent matching
- Required/optional entities
- Steps (with types: deterministic, llm, hitl, conditional)
- Role-based access control
- Confirmation and write action requirements

Step types:
- "deterministic": plain Python function, no LLM call
- "llm": requires LLM to process (collect info, disambiguate, summarize)
- "hitl": requires human confirmation before proceeding
- "conditional": branching step based on workflow state
"""

from user.constants import UserRoleChoices

# Roles grouped for convenience
_ADMIN_ROLES = [
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.OWNER,
]

_STAFF_ROLES = _ADMIN_ROLES + [
    UserRoleChoices.PROJECT_MANAGER,
]

_ALL_INTERNAL_ROLES = _STAFF_ROLES + [
    UserRoleChoices.DESIGN_LEAD,
    UserRoleChoices.PRODUCTION_LEAD,
]

WORKFLOW_REGISTRY = {
    "create_client": {
        "id": "create_client",
        "name": "Create Client",
        "type": "guided_write",
        "agent": "client_management",
        "triggers": [
            "create a new client",
            "add client",
            "set up a new account",
            "new customer",
            "add a company",
        ],
        "required_entities": ["client_name"],
        "optional_entities": [
            "parent_company",
            "contact_email",
            "phone",
            "status",
            "address",
        ],
        "steps": [
            {
                "name": "check_duplicate_clients",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_handlers.check_duplicate_clients",
            },
            {
                "name": "collect_missing_fields",
                "type": "llm",
                "description": "Ask user for required/optional fields not yet provided",
            },
            {
                "name": "build_client_preview",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_handlers.build_client_preview",
            },
            {
                "name": "confirm_creation",
                "type": "hitl",
                "description": "User confirms or edits the client record before saving",
            },
            {
                "name": "execute_create_client",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_handlers.execute_create_client",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "create_task": {
        "id": "create_task",
        "name": "Create Task",
        "type": "guided_write",
        "agent": "task_management",
        "triggers": [
            "create a task",
            "add a task",
            "new task",
            "create task for",
        ],
        "required_entities": ["project_id", "task_name"],
        "optional_entities": [
            "description",
            "priority",
            "due_date",
            "assignee",
        ],
        "steps": [
            {
                "name": "resolve_project",
                "type": "conditional",
                "description": "Check if project_id is in focus context; if not, ask user",
            },
            {
                "name": "collect_task_details",
                "type": "llm",
                "description": "Gather task name, description, priority, due date",
            },
            {
                "name": "confirm_task",
                "type": "hitl",
                "description": "User confirms task details",
            },
            {
                "name": "execute_create_task",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.task_handlers.execute_create_task",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "search_client": {
        "id": "search_client",
        "name": "Search Client",
        "type": "retrieval",
        "agent": "client_management",
        "triggers": [
            "find client",
            "search client",
            "look up client",
            "client info",
        ],
        "required_entities": ["query"],
        "optional_entities": [],
        "steps": [
            {
                "name": "execute_search",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_handlers.execute_search_clients",
            },
            {
                "name": "present_results",
                "type": "llm",
                "description": "Format and present search results to user",
            },
        ],
        "confirm_required": False,
        "allowed_roles": _ALL_INTERNAL_ROLES,
    },
    # -------------------------------------------------------------------------
    # Quote Workflows
    # -------------------------------------------------------------------------
    "create_quote": {
        "id": "create_quote",
        "name": "Create Quote",
        "type": "guided_write",
        "agent": "quote_management",
        "triggers": [
            "create a quote",
            "create quote",
            "new quote",
            "build a quote",
            "make a quote",
            "quote for",
            "price up an order",
            "price this order",
            "draft a quote",
        ],
        "required_entities": ["client"],
        "optional_entities": [
            "title",
            "project_id",
            "line_items",
            "service_lines",
            "notes",
            "client_message",
            "tax_rate",
            "shipping_cost",
        ],
        "steps": [
            {
                "name": "resolve_client",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.quote_handlers.resolve_client_for_quote",
                "description": "Resolve client User from client_name, client_email, or client_id",
            },
            {
                "name": "gather_quote_context",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.quote_handlers.gather_quote_context",
                "description": (
                    "Load client profile (billing/tax settings), last 5 quotes with cost breakdowns, "
                    "product inventory matches, and active vendor services so Bravo can pre-fill "
                    "cost suggestions and prompt the user to confirm or correct them."
                ),
            },
            {
                "name": "collect_quote_items",
                "type": "llm",
                "description": (
                    "Ask user for: quote title (or auto-generate), line items "
                    "(description, category, quantity, color, vendor_name), service lines "
                    "(description, hours, rate_per_hour), notes, tax_rate. "
                    "Identify category from product type: "
                    "shirts/hoodies/hats/giveaways/socks/spices_domestic/spices_lv."
                ),
            },
            {
                "name": "resolve_products_for_items",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.quote_handlers.resolve_products_for_items",
                "description": (
                    "Auto-search inventory catalog for each line item by description/SKU/brand. "
                    "High-confidence single matches are auto-linked. "
                    "Ambiguous items have top-5 candidates stored in draft_payload['product_candidates'] "
                    "for the confirm_products step to present."
                ),
            },
            {
                "name": "confirm_products",
                "type": "llm",
                "description": (
                    "Present draft_payload['product_candidates'] to the user. "
                    "For items with candidates: show top 3 options with name, SKU, brand. "
                    "Ask user to confirm one, reject all (leave product unlinked), or search differently. "
                    "Use search_inventory_products tool if user wants to search for something specific. "
                    "After confirmation, store product_id in collected_entities['line_items'][i]['product_id']. "
                    "Skip entirely if all_products_resolved=True."
                ),
            },
            {
                "name": "load_pricing_context",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.quote_handlers.load_pricing_context",
                "description": "Load PricingRules from DB; identify missing cost components per item",
            },
            {
                "name": "collect_missing_costs",
                "type": "llm",
                "description": (
                    "Check draft_payload['missing_components']. "
                    "For each item with missing costs, ask the user in ONE message. "
                    "shirts → blank_cost, print_cost, tagging_cost. "
                    "hoodies → blank_cost, decoration_cost. "
                    "giveaways → item_cost. "
                    "hats/socks → range_price (pick within price_min–price_max). "
                    "spices → no costs needed (fixed price). "
                    "Skip this step entirely if all_costs_present=True."
                ),
            },
            {
                "name": "compute_and_preview",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.quote_handlers.compute_and_preview",
                "description": "Apply pricing rules; compute unit prices and line totals; build preview card",
            },
            {
                "name": "confirm_quote",
                "type": "hitl",
                "description": "User confirms the priced quote preview before it is written to the database",
            },
            {
                "name": "execute_create_quote",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.quote_handlers.execute_create_quote",
                "description": "Write Quote + QuoteLineItems + QuoteServiceLines atomically; call recalculate_totals()",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    # -------------------------------------------------------------------------
    # Opportunity Workflows
    # -------------------------------------------------------------------------
    "create_opportunity": {
        "id": "create_opportunity",
        "name": "Create Opportunity",
        "type": "guided_write",
        "agent": "opportunity_management",
        "triggers": [
            "create an opportunity",
            "log a new lead",
            "new opportunity",
            "add an opportunity",
            "intake for client",
            "log opportunity",
        ],
        "required_entities": ["client_id", "title"],
        "optional_entities": [
            "opportunity_type",
            "scope_summary",
            "estimated_budget",
            "target_date",
            "urgency",
            "source",
        ],
        "steps": [
            {
                "name": "resolve_client",
                "type": "conditional",
                "description": "Check focus context for client_id; if missing, ask user for client name/id",
            },
            {
                "name": "collect_opportunity_fields",
                "type": "llm",
                "description": "Gather title, type, scope, budget estimate, target date, urgency, source",
            },
            {
                "name": "build_opportunity_preview",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.opportunity_handlers.build_opportunity_preview",
            },
            {
                "name": "confirm_creation",
                "type": "hitl",
                "description": "User confirms opportunity details before saving",
            },
            {
                "name": "execute_create_opportunity",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.opportunity_handlers.execute_create_opportunity",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "qualify_opportunity": {
        "id": "qualify_opportunity",
        "name": "Qualify Opportunity",
        "type": "retrieval",
        "agent": "opportunity_management",
        "triggers": [
            "qualify opportunity",
            "is the opportunity ready",
            "check opportunity readiness",
            "qualify this lead",
        ],
        "required_entities": ["opportunity_id"],
        "optional_entities": [],
        "steps": [
            {
                "name": "run_qualification_check",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.opportunity_handlers.run_qualification_check",
            },
            {
                "name": "present_results",
                "type": "llm",
                "description": "Present qualification checklist and recommend next steps",
            },
        ],
        "confirm_required": False,
        "allowed_roles": _STAFF_ROLES,
    },
    # -------------------------------------------------------------------------
    # Proposal Workflows
    # -------------------------------------------------------------------------
    "prepare_proposal": {
        "id": "prepare_proposal",
        "name": "Prepare Proposal",
        "type": "guided_write",
        "agent": "proposal_management",
        "triggers": [
            "prepare a proposal",
            "build a proposal",
            "help me with a proposal",
            "start a proposal",
            "create proposal version",
            "revise the proposal",
            "create a new proposal version",
        ],
        "required_entities": ["proposal_id"],
        "optional_entities": [
            "est_price",
            "est_delivery_date",
            "scope_notes",
            "change_summary",
            "proposal_title",
            "intro_letter",
            "opportunity_summary",
            "approach",
            "objectives",
            "phases",
            "timeline_summary",
            "timeline_weeks",
            "revision_rounds",
            "fee_schedule",
            "terms",
            "hourly_rate",
        ],
        "steps": [
            {
                "name": "load_proposal",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.load_proposal",
            },
            {
                "name": "check_readiness",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.check_readiness",
            },
            {
                "name": "collect_revision_details",
                "type": "llm",
                "description": "Gather what changed, new pricing, delivery date, scope notes",
            },
            {
                "name": "build_version_preview",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.build_version_preview",
            },
            {
                "name": "confirm_version",
                "type": "hitl",
                "description": "User confirms new version details before saving",
            },
            {
                "name": "execute_create_version",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.execute_create_version",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "create_quote_proposal": {
        "id": "create_quote_proposal",
        "name": "Create Proposal from Quote",
        "type": "guided_write",
        "agent": "quote_management",
        "triggers": [
            "create a proposal",
            "create proposal",
            "proposal for this quote",
            "build proposal from quote",
            "make a proposal",
            "generate proposal",
            "build proposal for",
            "proposal from quote",
            "draft a proposal",
        ],
        "required_entities": ["quote_id"],
        "optional_entities": [
            "client_email",
            "project_type",
            "project_description",
            "why_now",
            "client_industry",
            "client_contact_name",
            "tone",
            "template_id",
            "valid_days",
        ],
        "steps": [
            {
                "name": "resolve_quote",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.resolve_quote_for_proposal",
                "description": "Load quote, verify no existing proposal, extract client and pricing context",
            },
            {
                "name": "collect_project_info",
                "type": "llm",
                "description": (
                    "Ask the user for project context to improve the AI-generated proposal copy. "
                    "Collect: project_type (seo/website/campaign/merchandise/other), "
                    "project_description (2-3 sentences about what the client needs), "
                    "why_now (what's driving this project), "
                    "client_industry (what the client does). "
                    "If the user already provided these in conversation, confirm rather than re-ask."
                ),
            },
            {
                "name": "generate_sections",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.generate_proposal_sections",
                "description": "Generate 7 AI-written proposal sections using vault rules and project context",
            },
            {
                "name": "preview_proposal",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.preview_quote_proposal",
                "description": "Build preview card with template name, section summaries, and quote metadata",
            },
            {
                "name": "confirm_creation",
                "type": "hitl",
                "description": "User reviews proposal preview (sections, template, client info) and approves creation",
            },
            {
                "name": "execute_create_proposal",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.execute_create_quote_proposal",
                "description": "Create quoting.Proposal with cached sections injected into GrapesJS template",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "create_standalone_proposal": {
        "id": "create_standalone_proposal",
        "name": "Create Standalone Proposal",
        "type": "guided_write",
        "agent": "proposal_management",
        "triggers": [
            "create a proposal",
            "create proposal",
            "new proposal",
            "build a proposal",
            "make a proposal",
            "generate proposal",
            "draft a proposal",
            "help me create a proposal",
            "help me with a proposal",
            "start a proposal",
        ],
        "required_entities": ["client"],
        "optional_entities": [
            "title",
            "proposal_type",
            "est_delivery_date",
            "scope_summary",
            "approach_notes",
            "objectives",
            "phases",
            "timeline_notes",
            "terms_notes",
        ],
        "steps": [
            {
                "name": "collect_proposal_info",
                "type": "llm",
                "description": (
                    "Gather proposal details from the user ONE QUESTION AT A TIME. "
                    "Collect: title, proposal_type (merchandise/design/print/branding/website/photography/other), "
                    "est_delivery_date, client name/email, scope summary (what the client needs and why), "
                    "approach notes (how LFB will execute), objectives (list of goals), "
                    "phases with pricing (name + fee per phase), timeline, terms/assumptions. "
                    "Use information already provided in conversation — don't re-ask. "
                    "For pricing: if merchandise, ask for line items; if design/dev, ask for phases with fees."
                ),
            },
            {
                "name": "resolve_client",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.resolve_client_for_standalone",
                "description": "Search client by name or email from collected entities",
            },
            {
                "name": "generate_proposal_content",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.generate_standalone_proposal_content",
                "description": "AI-generate polished proposal sections from rough user inputs using vault rules",
            },
            {
                "name": "preview_proposal",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.build_standalone_proposal_preview",
                "description": "Build preview card with title, client, sections, and pricing summary",
            },
            {
                "name": "confirm_creation",
                "type": "hitl",
                "description": "User reviews proposal preview (client, title, sections, pricing) and approves creation",
            },
            {
                "name": "execute_create_proposal",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.execute_create_standalone_proposal",
                "description": "Atomically create ProjectProposal (DRAFT) + first ProposalVersion with AI-generated content",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "check_proposal_readiness": {
        "id": "check_proposal_readiness",
        "name": "Check Proposal Readiness",
        "type": "retrieval",
        "agent": "proposal_management",
        "triggers": [
            "is the proposal ready",
            "check proposal readiness",
            "proposal checklist",
            "can we send the proposal",
        ],
        "required_entities": ["proposal_id"],
        "optional_entities": [],
        "steps": [
            {
                "name": "run_readiness_check",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.proposal_handlers.check_readiness",
            },
            {
                "name": "present_results",
                "type": "llm",
                "description": "Present readiness checklist and recommend next steps",
            },
        ],
        "confirm_required": False,
        "allowed_roles": _STAFF_ROLES,
    },
    # -------------------------------------------------------------------------
    # Purchase Order Workflows
    # -------------------------------------------------------------------------
    "create_purchase_order": {
        "id": "create_purchase_order",
        "name": "Create Purchase Order",
        "type": "guided_write",
        "agent": "purchase_order_management",
        "triggers": [
            "create a purchase order",
            "new purchase order",
            "create a po",
            "new po for",
            "place an order with vendor",
        ],
        "required_entities": ["vendor_id", "items"],
        "optional_entities": [
            "project_id",
            "client_id",
            "due_date",
            "notes",
            "ship_via",
        ],
        "steps": [
            {
                "name": "resolve_vendor",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.purchase_order_handlers.resolve_vendor",
            },
            {
                "name": "collect_po_details",
                "type": "llm",
                "description": "Gather vendor, items (product, quantity, unit cost), project link, due date",
            },
            {
                "name": "build_po_preview",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.purchase_order_handlers.build_po_preview",
            },
            {
                "name": "confirm_po",
                "type": "hitl",
                "description": "User confirms PO details before placing the order",
            },
            {
                "name": "execute_create_purchase_order",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.purchase_order_handlers.execute_create_purchase_order",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "receive_shipment": {
        "id": "receive_shipment",
        "name": "Receive Shipment",
        "type": "guided_write",
        "agent": "purchase_order_management",
        "triggers": [
            "receive shipment",
            "receive against po",
            "record receiving",
            "shipment arrived",
            "receive items for po",
        ],
        "required_entities": ["po_id", "received_items"],
        "optional_entities": ["notes"],
        "steps": [
            {
                "name": "resolve_po",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.purchase_order_handlers.resolve_po_for_receiving",
            },
            {
                "name": "collect_received_quantities",
                "type": "llm",
                "description": "Show PO items and ask user which items and quantities were received",
            },
            {
                "name": "build_receiving_preview",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.purchase_order_handlers.build_receiving_preview",
            },
            {
                "name": "confirm_receiving",
                "type": "hitl",
                "description": "User confirms received quantities before updating inventory",
            },
            {
                "name": "execute_receive_shipment",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.purchase_order_handlers.execute_receive_shipment",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _ALL_INTERNAL_ROLES,
    },
    # -------------------------------------------------------------------------
    # CO Intake Workflows
    # -------------------------------------------------------------------------
    "create_sales_order": {
        "id": "create_sales_order",
        "name": "Create Sales Order (CO)",
        "type": "guided_write",
        "agent": "sales_order_management",
        "triggers": [
            "new order",
            "new co",
            "create co",
            "client order",
            "create a sales order",
            "new sales order",
            "create order from email",
            "create order from transcript",
        ],
        "required_entities": [],
        "optional_entities": [
            "client_id",
            "client_name",
            "client_email",
            "project_id",
            "project_name",
            "source_email_id",
            "source_fireflies_id",
        ],
        "steps": [
            {
                "name": "resolve_source",
                "type": "conditional",
                "description": "Determine source: email, transcript, slack, or manual",
            },
            {
                "name": "extract_order_data",
                "type": "llm",
                "description": "Extract products, quantities, client info from source content",
            },
            {
                "name": "confirm_order",
                "type": "hitl",
                "description": "User confirms extracted order data before creating CO",
            },
            {
                "name": "execute_create_order",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.co_handlers.execute_create_co",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "activate_sales_order": {
        "id": "activate_sales_order",
        "name": "Activate Sales Order",
        "type": "guided_write",
        "agent": "sales_order_management",
        "triggers": [
            "activate order",
            "activate co",
            "confirm order",
            "approve order",
        ],
        "required_entities": ["order_id"],
        "optional_entities": [],
        "steps": [
            {
                "name": "check_badges",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.co_handlers.check_co_activation",
            },
            {
                "name": "confirm_activation",
                "type": "hitl",
                "description": "User confirms CO activation (Draft → Active)",
            },
            {
                "name": "execute_activate",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.co_handlers.execute_activate_co",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    # -------------------------------------------------------------------------
    # Billing Workflows
    # -------------------------------------------------------------------------
    "create_invoice": {
        "id": "create_invoice",
        "name": "Create Invoice",
        "type": "guided_write",
        "agent": "billing_management",
        "triggers": [
            "create an invoice",
            "new invoice",
            "invoice this project",
            "bill the client",
            "generate invoice",
        ],
        "required_entities": ["project_id"],
        "optional_entities": [
            "product_lines",
            "vendor_service_lines",
            "additional_fee_lines",
            "task_lines",
            "notes",
            "due_date",
            "tax_type",
            "tax_value",
            "discount_type",
            "discount_value",
        ],
        "steps": [
            {
                "name": "resolve_project",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.billing_handlers.resolve_project_for_invoice",
            },
            {
                "name": "get_billable_items",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.billing_handlers.get_billable_items",
            },
            {
                "name": "collect_invoice_details",
                "type": "llm",
                "description": "Present billable items and gather line items, fees, terms, and due date",
            },
            {
                "name": "build_invoice_preview",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.billing_handlers.build_invoice_preview",
            },
            {
                "name": "confirm_invoice",
                "type": "hitl",
                "description": "User confirms invoice details before creating",
            },
            {
                "name": "execute_create_invoice",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.billing_handlers.execute_create_invoice",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    # -------------------------------------------------------------------------
    # Shipment Workflows
    # -------------------------------------------------------------------------
    "create_shipment": {
        "id": "create_shipment",
        "name": "Create Shipment",
        "type": "guided_write",
        "agent": "shipment_management",
        "triggers": [
            "create a shipment",
            "create shipment",
            "ship order",
            "ship this order",
            "set up shipment",
            "dispatch order",
            "send order",
            "new shipment",
            "create a new shipment",
            "prepare shipment",
        ],
        "required_entities": ["task_or_order"],
        "optional_entities": ["tracking_number", "ship_via"],
        "steps": [
            {
                "name": "resolve_context",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.shipment_handlers.resolve_shipment_context",
                "description": "Resolve CO items, client, and address options from task or order",
            },
            {
                "name": "collect_addresses_and_items",
                "type": "llm",
                "description": (
                    "Present CO items (ask if any should be removed), confirm ship-to address "
                    "(auto-select client default or ask if multiple), present LFB addresses for "
                    "ship-from/return-to, ask about tracking number."
                ),
            },
            {
                "name": "confirm_shipment",
                "type": "hitl",
                "description": "User reviews full shipment summary before creation",
            },
            {
                "name": "execute_create_shipment",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.shipment_handlers.execute_create_shipment",
                "description": "Write Shipment + ShipmentItems to DB in pending status",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _ALL_INTERNAL_ROLES,
    },
    # -------------------------------------------------------------------------
    # Address Workflows
    # -------------------------------------------------------------------------
    "create_address": {
        "id": "create_address",
        "name": "Create Address",
        "type": "guided_write",
        "agent": "address_management",
        "triggers": [
            "create address",
            "add address",
            "new address",
            "add shipping address",
            "create a new address",
            "add a new address",
            "new warehouse address",
            "create warehouse address",
        ],
        "required_entities": ["address_line1", "city", "state", "postal_code"],
        "optional_entities": ["name", "phone", "user_id", "is_shipping_address", "is_billing_address"],
        "steps": [
            {
                "name": "collect_address_fields",
                "type": "llm",
                "description": "Collect required address fields and whether it's an LFB or client address",
            },
            {
                "name": "confirm_address",
                "type": "hitl",
                "description": "User confirms address details before saving",
            },
            {
                "name": "execute_create_address",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.address_handlers.execute_create_address",
                "description": "Write Address row to DB",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _ALL_INTERNAL_ROLES,
    },
    "update_address": {
        "id": "update_address",
        "name": "Update Address",
        "type": "guided_write",
        "agent": "address_management",
        "triggers": [
            "update address",
            "edit address",
            "change address",
            "modify address",
            "fix address",
            "correct address",
        ],
        "required_entities": ["address_id"],
        "optional_entities": [
            "address_line1", "address_line2", "city", "state", "postal_code",
            "name", "phone", "email",
        ],
        "steps": [
            {
                "name": "collect_update_fields",
                "type": "llm",
                "description": "Ask which address to update and which fields to change",
            },
            {
                "name": "confirm_update",
                "type": "hitl",
                "description": "User confirms changes before saving",
            },
            {
                "name": "execute_update_address",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.address_handlers.execute_update_address",
                "description": "Patch Address fields in DB",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _ALL_INTERNAL_ROLES,
    },
    # -------------------------------------------------------------------------
    # Slack Messaging Workflows
    # -------------------------------------------------------------------------
    "send_slack": {
        "id": "send_slack",
        "name": "Send Slack Message",
        "type": "guided_write",
        "agent": "slack_management",
        "triggers": [
            "send slack message",
            "send a slack",
            "message on slack",
            "slack this to",
            "notify on slack",
            "post to slack",
            "slack the team",
        ],
        "required_entities": ["message"],
        "optional_entities": ["project_id", "channel_id", "thread_ts"],
        "steps": [
            {
                "name": "resolve_slack_target",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.slack_handlers.resolve_slack_target",
                "description": "Resolve target Slack channel from project_id or channel_id",
            },
            {
                "name": "collect_message",
                "type": "llm",
                "description": "Confirm message text and target channel with user",
            },
            {
                "name": "confirm_send",
                "type": "hitl",
                "description": "User approves before the message is posted",
            },
            {
                "name": "execute_send_slack",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.slack_handlers.execute_send_slack",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    # -------------------------------------------------------------------------
    # Status Update Workflow
    # -------------------------------------------------------------------------
    "update_status": {
        "id": "update_status",
        "name": "Update Status",
        "type": "guided_write",
        "agent": "general_management",
        "triggers": [
            "update status",
            "change status",
            "mark as",
            "set status to",
            "move to",
            "change this to",
        ],
        "required_entities": ["entity_type", "entity_id", "new_status"],
        "optional_entities": ["notes"],
        "steps": [
            {
                "name": "resolve_entity_for_status",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.status_handlers.resolve_entity_for_status",
                "description": "Load current status and valid transitions for the target entity",
            },
            {
                "name": "collect_new_status",
                "type": "llm",
                "description": "Present current status and ask which status to move to",
            },
            {
                "name": "confirm_status_change",
                "type": "hitl",
                "description": "User confirms the status transition before saving",
            },
            {
                "name": "execute_update_status",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.status_handlers.execute_update_status",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _ALL_INTERNAL_ROLES,
    },
    # -------------------------------------------------------------------------
    # Notification / Alert Workflows
    # -------------------------------------------------------------------------
    "send_notification": {
        "id": "send_notification",
        "name": "Send In-App Notification",
        "type": "guided_write",
        "agent": "general_management",
        "triggers": [
            "send notification",
            "notify user",
            "send an alert",
            "send in-app notification",
            "notify team member",
        ],
        "required_entities": ["recipient_ids", "title", "body"],
        "optional_entities": ["notification_type"],
        "steps": [
            {
                "name": "build_notification_preview",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.notification_handlers.build_notification_preview",
            },
            {
                "name": "confirm_notification",
                "type": "hitl",
                "description": "User confirms recipients and message before delivery",
            },
            {
                "name": "execute_send_notification",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.notification_handlers.execute_send_notification",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "scope_alert": {
        "id": "scope_alert",
        "name": "Scope Alert (Internal)",
        "type": "auto_write",
        "agent": "general_management",
        "triggers": [
            "scope alert",
            "internal alert",
            "flag this",
            "raise an alert",
            "alert on project",
        ],
        "required_entities": ["message"],
        "optional_entities": ["scope_type", "scope_id", "alert_level"],
        "steps": [
            {
                "name": "execute_scope_alert",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.notification_handlers.execute_scope_alert",
                "description": "Auto-deliver scoped alert to relevant stakeholders — no HITL gate",
            },
        ],
        "confirm_required": False,
        "allowed_roles": _ALL_INTERNAL_ROLES,
    },
    # ─────────────────────────────────────────────
    # CLIENT PORTAL WORKFLOWS
    # ─────────────────────────────────────────────
    "request_revision": {
        "id": "request_revision",
        "name": "Request Revision",
        "type": "guided_write",
        "agent": "project_management",
        "triggers": [
            "request revision",
            "request a revision",
            "i need changes",
            "need changes on",
            "please make changes",
            "revise this",
            "revise my project",
            "i have feedback",
            "can you make changes",
            "please update the design",
        ],
        "required_entities": ["project_id", "revision_notes"],
        "optional_entities": ["project_code"],
        "steps": [
            {
                "name": "resolve_project_for_revision",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_portal_handlers.resolve_project_for_revision",
            },
            {
                "name": "collect_revision_details",
                "type": "llm",
                "description": (
                    "If the project wasn't identified or revision notes are missing, "
                    "ask the client which project they're referring to and what changes they need."
                ),
            },
            {
                "name": "confirm_revision_request",
                "type": "hitl",
                "description": "Client reviews the revision request details before submitting",
            },
            {
                "name": "execute_request_revision",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_portal_handlers.execute_request_revision",
            },
        ],
        "confirm_required": True,
        "allowed_roles": [UserRoleChoices.CLIENT],
    },
    "approve_deliverable": {
        "id": "approve_deliverable",
        "name": "Approve Quote or Proposal",
        "type": "guided_write",
        "agent": "project_management",
        "triggers": [
            "approve the quote",
            "approve quote",
            "i approve the quote",
            "accept the quote",
            "approve the proposal",
            "approve proposal",
            "i approve the proposal",
            "accept the proposal",
            "looks good, proceed",
            "looks good proceed",
            "let's move forward",
            "let's proceed",
        ],
        "required_entities": ["deliverable_type", "deliverable_id"],
        "optional_entities": ["notes"],
        "steps": [
            {
                "name": "load_deliverable_for_approval",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_portal_handlers.load_deliverable_for_approval",
            },
            {
                "name": "collect_missing_details",
                "type": "llm",
                "description": (
                    "If the deliverable type or ID is missing, ask the client "
                    "whether they want to approve a quote or proposal and which one."
                ),
            },
            {
                "name": "confirm_approval",
                "type": "hitl",
                "description": "Client confirms they want to approve, optionally adding notes",
            },
            {
                "name": "execute_approve_deliverable",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_portal_handlers.execute_approve_deliverable",
            },
        ],
        "confirm_required": True,
        "allowed_roles": [UserRoleChoices.CLIENT],
    },
}


def get_workflow_by_trigger(user_message: str) -> dict | None:
    """Match a user message to a workflow config by trigger phrases."""
    message_lower = user_message.lower().strip()
    for workflow_id, config in WORKFLOW_REGISTRY.items():
        for trigger in config["triggers"]:
            if trigger in message_lower:
                return config
    return None
