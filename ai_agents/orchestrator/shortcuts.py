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
    (
        re.compile(r"\b(show|get|view)\b.+\bproposal\b", re.I),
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
    (
        re.compile(r"\b(margin|profitability|gross\s+profit)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bAR\s+aging\b|\baccounts?\s+receivable\s+aging\b", re.I),
        "reporting",
        None,
    ),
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
        re.compile(r"\bhours?\s+(logged|tracked)\b|\btime\s+logged\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bvendor\s+(lead\s+times?|spend|performance)\b", re.I),
        "reporting",
        None,
    ),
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
    (
        re.compile(r"\bclient\s+(order\s+history|billing\s+summary|revenue)\b", re.I),
        "reporting",
        None,
    ),
    (
        re.compile(r"\bprocurement\s+spend\b", re.I),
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
