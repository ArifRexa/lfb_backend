"""
Shortcut Routing — bypass the supervisor LLM call for common intents.

Pattern-matches user messages to (agent_name, workflow_id) tuples.
Falls back to supervisor if no pattern matches.
"""

import re
from typing import Optional

# Each entry: (compiled_regex, agent_name, workflow_id_or_None)
_SHORTCUT_PATTERNS: list[tuple[re.Pattern, str, str | None]] = [
    # Task creation / management
    (
        re.compile(r"\b(create|add|new)\b.+\btask\b", re.I),
        "task_management",
        "create_task",
    ),
    (re.compile(r"\btask\b.+\b(for|in|on)\b", re.I), "task_management", None),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\btasks?\b", re.I),
        "task_management",
        None,
    ),
    (re.compile(r"\b(pending|overdue|my)\b\s+tasks?\b", re.I), "task_management", None),
    (
        re.compile(r"\btask\s+(stats|statistics|analytics|workload)\b", re.I),
        "task_management",
        None,
    ),
    (
        re.compile(r"\b(assign|update|change)\b.+\btask\b", re.I),
        "task_management",
        None,
    ),
    # Proposal from quote — must come before generic quote patterns so
    # "create proposal for quote QT-00005" doesn't match "create.+quote".
    (
        re.compile(
            r"\b(create|make|build|draft|generate|start|write)\b.+\bproposal\b.*"
            r"\b(quote|QT-\d+|from\s+quote|for\s+quote)\b",
            re.I,
        ),
        "quote_management",
        "create_quote_proposal",
    ),
    (
        re.compile(
            r"\b(quote|QT-\d+|from\s+quote|for\s+quote)\b.*"
            r"\b(create|make|build|draft|generate|start|write)\b.+\bproposal\b",
            re.I,
        ),
        "quote_management",
        "create_quote_proposal",
    ),
    # Quote management — must come before order management so "create a quote"
    # doesn't fall through to the generic order shortcut.
    (
        re.compile(r"\b(create|build|make|draft|new)\b.+\bquote\b", re.I),
        "quote_management",
        "create_quote",
    ),
    (
        re.compile(r"\bquote\s+for\b", re.I),
        "quote_management",
        "create_quote",
    ),
    (
        re.compile(r"\bprice\s+(up\s+)?(an?\s+)?order\s+for\b", re.I),
        "quote_management",
        "create_quote",
    ),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bquotes?\b", re.I),
        "quote_management",
        None,
    ),
    (
        re.compile(r"\bQT-\d+\b", re.I),
        "quote_management",
        None,
    ),
    (
        re.compile(r"\b(send|approve|reject|convert)\b.+\bquote\b", re.I),
        "quote_management",
        None,
    ),
    # Client management
    (
        re.compile(r"\b(create|add|new)\b.+\bclient\b", re.I),
        "client_management",
        "create_client",
    ),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bclients?\b", re.I),
        "client_management",
        None,
    ),
    (
        re.compile(r"\b(update|change|edit)\b.+\bclient\b", re.I),
        "client_management",
        None,
    ),
    (
        re.compile(r"\bclient\s+(stats|statistics|details|info)\b", re.I),
        "client_management",
        None,
    ),
    # Project management
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bprojects?\b", re.I),
        "project_management",
        None,
    ),
    (
        re.compile(r"\bproject\s+(stats|statistics|details|status)\b", re.I),
        "project_management",
        None,
    ),
    (
        re.compile(r"\b(update|change)\b.+\bproject\s+status\b", re.I),
        "project_management",
        None,
    ),
    # Purchase Order management
    (
        re.compile(r"\b(create|add|new)\b.+\b(purchase\s*order|PO)\b", re.I),
        "purchase_order_management",
        "create_purchase_order",
    ),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\b(purchase\s*orders?|POs?)\b", re.I),
        "purchase_order_management",
        None,
    ),
    (
        re.compile(r"\b(pending|placed|delivered)\b\s+(purchase\s*orders?|POs?)\b", re.I),
        "purchase_order_management",
        None,
    ),
    (
        re.compile(r"\b(search|find|show|list|about|details|tell\s+me)\b.*\bvendors?\b", re.I),
        "vendor_management",
        None,
    ),
    (
        re.compile(r"\bvendor\s+(details?|services?|pricing)\b", re.I),
        "vendor_management",
        None,
    ),
    (
        re.compile(r"\babout\b.*\bvendor\b", re.I),
        "vendor_management",
        None,
    ),
    (
        re.compile(r"\btrack.*shipment\b", re.I),
        "shipment_management",
        None,
    ),
    # Invoice creation — must come BEFORE order shortcut so "create the invoice
    # for that order" routes to billing, not order_management.
    (
        re.compile(r"\b(create|send|generate|make|draft)\b.+\binvoice\b", re.I),
        "billing_management",
        None,
    ),
    # Billing status — explicitly route to billing so "billing status for X"
    # doesn't fall through to project_management.
    (
        re.compile(r"\bbilling\s+status\b", re.I),
        "billing_management",
        None,
    ),
    # Order management
    (re.compile(r"\b(create|add|new)\b.+\border\b", re.I), "order_management", None),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\borders?\b", re.I),
        "order_management",
        None,
    ),
    (
        re.compile(r"\border\s+(stats|statistics|details|status)\b", re.I),
        "order_management",
        None,
    ),
    # Email management
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bemails?\b", re.I),
        "email_management",
        None,
    ),
    (
        re.compile(r"\bemail\s+(thread|threads|from|about)\b", re.I),
        "email_management",
        None,
    ),
    (re.compile(r"\b(recent|latest)\s+emails?\b", re.I), "email_management", None),
    (re.compile(r"\battachments?\s+(from|for|in)\b", re.I), "email_management", None),
    # Task generation
    (
        re.compile(r"\b(generate|break\s*down|bulk)\b.+\btasks?\b", re.I),
        "task_generator",
        None,
    ),
    # Opportunity management
    (
        re.compile(r"\b(create|add|log|new)\b.+\bopportunity\b", re.I),
        "opportunity_management",
        "create_opportunity",
    ),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bopportunit", re.I),
        "opportunity_management",
        None,
    ),
    (
        re.compile(r"\bqualify\b.+\bopportunity\b", re.I),
        "opportunity_management",
        "qualify_opportunity",
    ),
    (
        re.compile(r"\bOPP-\d+\b", re.I),
        "opportunity_management",
        None,
    ),
    (
        re.compile(r"\bconvert\b.+\bopportunity\b", re.I),
        "opportunity_management",
        None,
    ),
    # Proposal management
    # "create proposal" without quote context → proposal_management's
    # create_standalone_proposal workflow (Qwilr, versioned proposal).
    (
        re.compile(
            r"\b(create|make|build|draft|generate|start|write)\b.+\bproposals?\b", re.I
        ),
        "proposal_management",
        "create_standalone_proposal",
    ),
    # "help me / I need / I want ... proposal" → standalone proposal workflow.
    (
        re.compile(
            r"\b(help\s+me|i\s+need|i\s+want)\b.+\bproposals?\b", re.I
        ),
        "proposal_management",
        "create_standalone_proposal",
    ),
    (
        re.compile(r"\b(show|get|view)\b.+\bproposals?\b", re.I),
        "proposal_management",
        None,
    ),
    (
        re.compile(r"\b(revise|revision|update|new\s+version)\b.+\bproposal\b", re.I),
        "proposal_management",
        "prepare_proposal",
    ),
    (
        re.compile(r"\b(approve|reject)\b.+\bproposal\b", re.I),
        "proposal_management",
        None,
    ),
    (
        re.compile(r"\bproposal\s+(ready|readiness|checklist|versions?)\b", re.I),
        "proposal_management",
        None,
    ),
    (
        re.compile(r"\bcompare\b.+\bproposal\b", re.I),
        "proposal_management",
        None,
    ),
    (
        re.compile(r"\bpricing\s+reference\b", re.I),
        "proposal_management",
        None,
    ),
    # Inventory management
    # Note: CLIENT users never reach shortcuts (they fast-path to client_portal),
    # so no client_portal entry is needed here — it was dead code for clients
    # and routed staff to the wrong agent.
    (
        re.compile(r"\b(check|show|get)\b.+\b(stock|inventory)\b", re.I),
        "inventory_management",
        None,
    ),
    (
        re.compile(r"\blow[\s-]?stock\b", re.I),
        "inventory_management",
        None,
    ),
    (
        re.compile(r"\binventory\s+(summary|levels?|report)\b", re.I),
        "inventory_management",
        None,
    ),
    (
        re.compile(r"\b(adjust|move)\b.+\b(stock|inventory)\b", re.I),
        "inventory_management",
        None,
    ),
    (
        re.compile(r"\bstock\s+movement", re.I),
        "inventory_management",
        None,
    ),
    (
        re.compile(r"\bwarehouse\s+locations?\b", re.I),
        "inventory_management",
        None,
    ),
    # Reporting / Analytics — aggregate & cross-table queries
    # These must be listed BEFORE billing_management shortcuts so that
    # analytics phrases ("margin", "AR aging", "revenue analysis") are
    # captured here rather than falling to the lookup-only billing agent.

    # ── Margin / profitability ───────────────────────────────────────────────
    (
        re.compile(r"\b(margin|profitability|gross\s+profit)\b", re.I),
        "reporting",
        None,
    ),
    # ── AR aging ─────────────────────────────────────────────────────────────
    (
        re.compile(r"\bAR\s+aging\b|\baccounts?\s+receivable\s+aging\b", re.I),
        "reporting",
        None,
    ),
    # ── Outstanding AR / balance aggregates ──────────────────────────────────
    (
        re.compile(r"\boutstanding\s+(AR|accounts?\s+receivable|balance)\b|\bAR\s+outstanding\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bwhat.+outstanding\b.*(AR|invoices?|balance|owe)\b", re.I),
        "reporting",
        None,
    ),
    # ── Revenue aggregates ───────────────────────────────────────────────────
    (
        re.compile(r"\brevenue\s+(analysis|breakdown|summary|per|by|this|last)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\btotal\s+revenue\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bQ[1-4]\s+revenue\b|\brevenue\s+(Q[1-4]|YTD|this\s+year|this\s+quarter|last\s+quarter)\b", re.I),
        "reporting",
        None,
    ),
    # ── How much billed / what did we bill / total billed ───────────────────
    (
        re.compile(r"\bhow\s+much\s+(did\s+we\s+bill|was\s+billed|have\s+we\s+billed)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bwhat\s+(did\s+we|'s\s+our|was)\s+(total\s+)?(bill(ed)?|billing)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\btotal\s+(billed|billing|invoiced|collected)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bbilled\s+(this|last|YTD|in\s+[A-Z]|Q[1-4])\b", re.I),
        "reporting",
        None,
    ),
    # ── Cash collected / DSO ─────────────────────────────────────────────────
    (
        re.compile(r"\bcash\s+collected\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bdays?\s+sales?\s+outstanding\b|\bDSO\b", re.I),
        "reporting",
        None,
    ),
    # ── Past-due / overdue invoice aggregates ────────────────────────────────
    (
        re.compile(r"\bpast[\s-]due\s+invoices?\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\baverage\s+invoice\b|\binvoice\s+(average|size)\b", re.I),
        "reporting",
        None,
    ),
    # ── Time / hours ─────────────────────────────────────────────────────────
    (
        re.compile(r"\bhours?\s+(logged|tracked)\b|\btime\s+logged\b", re.I),
        "reporting",
        None,
    ),
    # ── Vendor analytics ─────────────────────────────────────────────────────
    (
        re.compile(r"\bvendor\s+(lead\s+times?|spend|performance|reliability|scorecard|frequency)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\baverage\s+lead\s+time\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bspend\s+(YTD|ranked|by\s+vendor|per\s+vendor|this\s+year)\b", re.I),
        "reporting",
        None,
    ),
    # ── PO aggregates ────────────────────────────────────────────────────────
    (
        re.compile(r"\bhow\s+many\s+POs?\b|\bhow\s+many\s+purchase\s+orders?\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bPOs?\s+(that\s+(arrived|were|are\s+still)|still\s+open|over\s+\$|frequency|awaiting\s+approval|arrived\s+late)\b", re.I),
        "reporting",
        None,
    ),
    # ── Task throughput / staff ───────────────────────────────────────────────
    (
        re.compile(r"\btask\s+(throughput|output|completion\s+rate)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bstaff\s+(productivity|output|performance)\b", re.I),
        "reporting",
        None,
    ),
    # ── Client analytics ─────────────────────────────────────────────────────
    (
        re.compile(r"\bclient\s+(order\s+history|billing\s+summary|revenue)\b", re.I),
        "reporting",
        None,
    ),
    # ── Order aggregates ─────────────────────────────────────────────────────
    (
        re.compile(r"\bhow\s+many\s+orders?\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\borders?\s+(blocked|on\s+hold|past\s+their|cycle\s+time|awaiting\s+PO|closed|completed)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\baverage\s+(order|cycle)\s+(time|cycle)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bproduction\s+(volume|throughput|cycle)\b", re.I),
        "reporting",
        None,
    ),
    # ── Procurement spend ────────────────────────────────────────────────────
    (
        re.compile(r"\bprocurement\s+spend\b", re.I),
        "reporting",
        None,
    ),
    # ── Inventory analytics ──────────────────────────────────────────────────
    (
        re.compile(r"\binventory\s+(value|turnover|by\s+client|utilization)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bbelow\s+(threshold|reorder\s+point)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bdays?\s+of\s+stock\b|\bstock[\s-]out\s+(risk|events?)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bsales?\s+velocity\b", re.I),
        "reporting",
        None,
    ),
    # ── Quote analytics ──────────────────────────────────────────────────────
    (
        re.compile(r"\bquote\s+(approval|acceptance|conversion)\s+rate\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bhow\s+many\s+quotes?\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bquotes?\s+(sent|pending\s+after|approved|rejected|stalled|that\s+became|became\s+orders?)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bquote[\s-]to[\s-](order|ship|CO)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\baverage\s+(margin|time)\s+on\s+quotes?\b", re.I),
        "reporting",
        None,
    ),
    # Billing management
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\binvoices?\b", re.I),
        "billing_management",
        None,
    ),
    (
        re.compile(r"\b(unpaid|overdue|outstanding)\b.+\binvoices?\b", re.I),
        "billing_management",
        None,
    ),
    (
        re.compile(r"\bbilling\s+(summary|report|stats)\b", re.I),
        "billing_management",
        None,
    ),
    (
        re.compile(r"\b(payable|vendor)\s+bills?\b", re.I),
        "billing_management",
        None,
    ),
    (
        re.compile(r"\bbillable\s+projects?\b", re.I),
        "billing_management",
        None,
    ),
    (
        re.compile(r"\binvoice\s+payments?\b", re.I),
        "billing_management",
        None,
    ),
    # Handoff management
    (
        re.compile(r"\b(ready|readiness)\s+(for|check)\s+(production|merch|shipping|billing)\b", re.I),
        "handoff_management",
        None,
    ),
    (
        re.compile(r"\bhand\s*(off|over)\b.+\b(to|for)\b", re.I),
        "handoff_management",
        None,
    ),
    (
        re.compile(r"\bwhat.+missing\s+(before|for)\b", re.I),
        "handoff_management",
        None,
    ),
    (
        re.compile(r"\bhandoff\s+(history|checklist|status)\b", re.I),
        "handoff_management",
        None,
    ),
    # Shipment management
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bshipments?\b", re.I),
        "shipment_management",
        None,
    ),
    (
        re.compile(r"\b(delayed|late|overdue)\b.+\bshipments?\b", re.I),
        "shipment_management",
        None,
    ),
    (
        re.compile(r"\bshipment\s+(status|details?|summary|tracking)\b", re.I),
        "shipment_management",
        None,
    ),
    (
        re.compile(r"\b(delivery|deliveries)\s+(status|summary)\b", re.I),
        "shipment_management",
        None,
    ),
    # Dashboard / Executive
    (
        re.compile(r"\bwhat\s+(needs?\s+)?attention\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\bwhat.+(at\s+)?risk\s+(this\s+)?week\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\bwhat\s+changed\s+today\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\b(my|personal)\s+(work\s+)?summary\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\boverdue\s+(tasks?|items?|work)\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\bdaily\s+(review|summary|report)\b", re.I),
        "dashboard",
        None,
    ),
    # Badges — all badge intents route to dashboard, which owns the full
    # badge toolset (read, get_badge_options, apply_badge_option, create,
    # resolve, escalate). Keeps routing simple: ONE agent owns badges so
    # users don't bounce between project/task/order agents with empty
    # lists when the intent is "what do I need to work on".
    (
        re.compile(r"\b(my|pending|open)\s+badges?\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\bbadges?\s+(i|that\s+i)\s+(need|have|should)\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\b(show|list|get|see|view)\b.+\bbadges?\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\b(blocking|warning|info)\s+badges?\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\bbadges?\s+(on|for)\s+(project|task|order|bill)\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\b(resolve|fix|close|apply|handle)\b.+\bbadges?\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\bhow\s+many\s+badges?\b", re.I),
        "dashboard",
        None,
    ),
    (
        re.compile(r"\bbadge\s+(count|summary|status|list)\b", re.I),
        "dashboard",
        None,
    ),
    # "what's my work" / "what's left on my plate" / "what do I need to do"
    # — classic badge/attention questions. Route to dashboard which
    # combines badges + attention items + overdue tasks.
    (
        re.compile(
            r"\bwhat.+(my\s+work|my\s+plate|i\s+(need|have)\s+to\s+do|"
            r"left\s+(for\s+me|on\s+my\s+plate|to\s+do))\b",
            re.I,
        ),
        "dashboard",
        None,
    ),
    (
        re.compile(
            r"\bwhat('s|\s+is)\s+(pending|left|outstanding)\b.+\b(me|my)\b",
            re.I,
        ),
        "dashboard",
        None,
    ),
    # Data Hygiene
    (
        re.compile(r"\b(find|detect|check)\b.+\bduplicates?\b", re.I),
        "data_hygiene",
        None,
    ),
    (
        re.compile(r"\bduplicate\s+(clients?|products?|vendors?)\b", re.I),
        "data_hygiene",
        None,
    ),
    (
        re.compile(r"\b(missing|incomplete)\s+data\b", re.I),
        "data_hygiene",
        None,
    ),
    (
        re.compile(r"\bdata\s+(quality|audit|hygiene|cleanup)\b", re.I),
        "data_hygiene",
        None,
    ),
    (
        re.compile(r"\bstale\s+(records?|projects?|opportunities?)\b", re.I),
        "data_hygiene",
        None,
    ),
    # Email Analysis
    (
        re.compile(r"\b(analyze|classify|what\s+does)\b.+\bemail\b", re.I),
        "email_analysis",
        None,
    ),
    (
        re.compile(r"\bemail\s+(intent|analysis|summary)\b", re.I),
        "email_analysis",
        None,
    ),
    (
        re.compile(r"\baction\s+items?\b.+\bemail\b", re.I),
        "email_analysis",
        None,
    ),
    (
        re.compile(r"\bunprocessed\s+emails?\b", re.I),
        "email_analysis",
        None,
    ),
    (
        re.compile(r"\bsummarize\b.+\b(email\s+)?thread\b", re.I),
        "email_analysis",
        None,
    ),
    # Email Action
    (
        re.compile(r"\b(create|add)\b.+\btask\b.+\b(from|based\s+on)\b.+\bemail\b", re.I),
        "email_action",
        None,
    ),
    (
        re.compile(r"\b(create|start)\b.+\bproject\b.+\b(from|based\s+on)\b.+\bemail\b", re.I),
        "email_action",
        None,
    ),
    (
        re.compile(r"\bdraft\b.+\b(reply|response)\b", re.I),
        "email_action",
        None,
    ),
    (
        re.compile(r"\b(respond|reply)\s+to\b.+\bemail\b", re.I),
        "email_action",
        None,
    ),
    # Slack
    (
        re.compile(r"\bslack\s+(message|channel|notification)\b", re.I),
        "slack_management",
        None,
    ),
    (
        re.compile(r"\b(search|find)\b.+\bslack\b", re.I),
        "slack_management",
        None,
    ),
    (
        re.compile(r"\bsend\b.+\bslack\b", re.I),
        "slack_management",
        None,
    ),
    (
        re.compile(r"\bslack\s+(for|linked\s+to)\b.+\bproject\b", re.I),
        "slack_management",
        None,
    ),
    # Client portal — revision requests
    (
        re.compile(r"\b(request|need|want|asking\s+for)\b.+\brevision\b", re.I),
        "client_portal",
        "request_revision",
    ),
    (
        re.compile(r"\b(revise|i\s+have\s+feedback)\b.+\bproject\b", re.I),
        "client_portal",
        "request_revision",
    ),
    (
        re.compile(r"\bi\s+need\s+(some\s+)?changes\b", re.I),
        "client_portal",
        "request_revision",
    ),
    (
        re.compile(r"\bplease\s+make\s+(some\s+)?changes\b", re.I),
        "client_portal",
        "request_revision",
    ),
    # Client portal — approve_deliverable workflow (ambiguous/polite phrases)
    # Direct phrases ("approve the quote", "I approve the proposal") go
    # through the client_portal agent which has ClientApproveQuoteTool /
    # ClientApproveProposalTool. Ambiguous phrases use the guided workflow.
    (
        re.compile(r"\baccept\s+the\s+(quote|proposal)\b", re.I),
        "client_portal",
        "approve_deliverable",
    ),
    (
        re.compile(r"\blooks\s+good[,.]?\s*(proceed|go\s+ahead|move\s+forward)?\b", re.I),
        "client_portal",
        "approve_deliverable",
    ),
    (
        re.compile(r"\blet.s\s+(proceed|move\s+forward|go\s+ahead)\b", re.I),
        "client_portal",
        "approve_deliverable",
    ),
    # Client portal — LFB catalog reads
    (
        re.compile(r"\bwhat\s+(types?|kind)?\s*(of\s+)?(projects?|work|services?)\b.+(lfb|you|bravo)\b", re.I),
        "client_portal",
        None,
    ),
    (
        re.compile(r"\bwhat\s+(do\s+you|can\s+you|does\s+lfb)\b.*(offer|make|design|handle|build)\b", re.I),
        "client_portal",
        None,
    ),
    # Client portal — activity and progress
    (
        re.compile(r"\b(what.s\s+happening|any\s+updates?|recent\s+activity)\b", re.I),
        "client_portal",
        None,
    ),
    (
        re.compile(r"\b(how\s+is|what.s\s+the\s+(progress|status))\b.+\bproject\b", re.I),
        "client_portal",
        None,
    ),
]


def match_shortcut(user_message: str) -> Optional[tuple[str, str | None]]:
    """
    Try to match a user message to a shortcut route.

    Returns:
        (agent_name, workflow_id) if matched, None otherwise.
    """
    message = user_message.strip()
    if not message:
        return None

    for pattern, agent_name, workflow_id in _SHORTCUT_PATTERNS:
        if pattern.search(message):
            return (agent_name, workflow_id)

    return None
