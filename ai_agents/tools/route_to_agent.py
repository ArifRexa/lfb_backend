"""
Unified Agent Routing Tool.

Replaces the per-agent `handoff_to_<target>` tools with ONE tool,
`route_to_agent`, whose `target` parameter is an enum of every routable
agent. The tool description embeds a rich capability catalog — each agent
has: owned entities, triggers, and explicit "NOT for" exclusions — plus a
disambiguation cheatsheet for common confusion pairs.

Why: the previous N-tool design forced each agent to pick from a small
fragmented subset (4-6 tools) with short descriptions, which caused the
LLM to mis-route on the first try and waste turns self-correcting. With
a single tool and the full catalog in view, the LLM picks the right
target on turn 1 in nearly all cases.

The tool returns the same `_handoff` sentinel as the legacy handoff tools
so the orchestrator's existing interception logic works unchanged.
"""

import logging
from typing import Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Routable agents — must match AGENT_REGISTRY keys in supervisor_agent.py
# ---------------------------------------------------------------------------

RoutableAgent = Literal[
    "client_management",
    "order_management",
    "task_management",
    "task_generator",
    "project_management",
    "project_creation",
    "billing_management",
    "purchase_order_management",
    "inventory_management",
    "shipment_management",
    "opportunity_management",
    "proposal_management",
    "email_management",
    "email_action",
    "email_analysis",
    "handoff_management",
    "dashboard",
    "data_hygiene",
    "slack_management",
    "fireflies_management",
]


# ---------------------------------------------------------------------------
# Capability catalog — embedded in the tool description
# ---------------------------------------------------------------------------

CAPABILITY_CATALOG = """\
Transfer the conversation to another specialist agent. Use this ONLY when
the user's request is outside your own domain. Pick the SINGLE best target
from the catalog below. If the request is inside your domain, do NOT call
this tool — answer directly with your own tools.

================================================================
AGENT CAPABILITY CATALOG (pick one `target` value)
================================================================

• client_management
  OWNS: Client, Customer, Contact, Company profile (name, phone, address, website).
  USE FOR: create/find/update client records; client stats; company info.
  TRIGGERS: "create client", "add customer Acme", "find client John", "update client phone", "who is this customer".
  NOT FOR: client's orders → order_management; client's invoices → billing_management; client's tasks → task_management; creating a project for the client → project_creation.

• order_management
  OWNS: SalesOrder, OrderItem, order_code, order status.
  USE FOR: create/search/update SALES orders, add line items, order stats, order totals.
  TRIGGERS: "create sales order", "new order for Acme", "SO #123", "order status", "add product to order 42", "month's order stats".
  NOT FOR: purchase orders / vendor POs → purchase_order_management; invoices → billing_management; shipment tracking → shipment_management.

• task_management
  OWNS: Task (individual), task_id, task status, task timer, task comment, assignment.
  USE FOR: create/search/update/assign individual tasks (1-2 at a time); analytics; pending/overdue views; timers.
  TRIGGERS: "create task", "assign task to Alice", "mark task done", "overdue tasks", "start timer on task 42", "task #18 details".
  NOT FOR: BULK task generation (3+ tasks, full project breakdown) → task_generator; project-level status → project_management.

• task_generator
  OWNS: Bulk task breakdown for a whole project.
  USE FOR: generating 3+ tasks at once, full project task plans, "break down this project into tasks".
  TRIGGERS: "generate all tasks for project", "create all tasks we need", "break down project into tasks", "full task list".
  NOT FOR: single task create/update → task_management.

• project_management
  OWNS: Existing Project, project_code, project status, project stats.
  USE FOR: query/search/view/stats on EXISTING projects; update project code or status.
  TRIGGERS: "show project MCL", "project status", "update project code", "Acme's projects", "project details".
  NOT FOR: CREATING a new project → project_creation; project's tasks → task_management; project's invoices → billing_management.

• project_creation
  OWNS: New ProjectRequest intake (multi-turn conversational).
  USE FOR: starting a BRAND NEW project request (merchandise, design, print, website) via guided intake.
  TRIGGERS: "create a new project", "new project request", "start a project for t-shirts", "I need a project for a logo".
  NOT FOR: viewing/updating existing projects → project_management.

• billing_management
  OWNS: Invoice (receivable), PayableBill, Payment, BillableProject.
  USE FOR: invoices we send, bills we pay, payment history, billable-hours projects, billing summaries.
  TRIGGERS: "invoice #123", "unpaid invoices", "billable projects", "bills to pay", "billing summary", "AR aging", "outstanding balance".
  NOT FOR: vendor POs → purchase_order_management; project creation → project_creation.

• purchase_order_management
  OWNS: PurchaseOrder (PO), Vendor, VendorServicePricing, po_code, po_status.
  USE FOR: create/search/update vendor POs; vendor CRUD; vendor pricing lookups.
  TRIGGERS: "create PO", "P.O. for vendor X", "new purchase order", "add vendor ABC Printing", "vendor pricing", "PO #45 status".
  NOT FOR: SALES orders → order_management; bills we receive (payable) → billing_management; stock levels → inventory_management.

• inventory_management
  OWNS: InventoryProduct, StockMovement, Location/Warehouse, stock_level.
  USE FOR: stock levels, in/out movements, low-stock alerts, warehouse locations, inventory summaries.
  TRIGGERS: "stock level", "low stock", "move 10 units to warehouse B", "inventory summary", "what's in warehouse A".
  NOT FOR: buying new stock (vendor PO) → purchase_order_management; selling stock → order_management.

• shipment_management
  OWNS: Shipment, tracking_number, carrier, delivery_status.
  USE FOR: shipment tracking, delivery status, delayed-shipment reports, carrier info.
  TRIGGERS: "shipment status", "tracking number", "delayed shipments", "when will order X ship", "FedEx delivery".
  NOT FOR: creating orders → order_management; POs → purchase_order_management.

• opportunity_management
  OWNS: Opportunity (pre-deal pipeline), opportunity_stage, qualification.
  USE FOR: create/qualify/update opportunities; convert opportunity → proposal or project.
  TRIGGERS: "new opportunity", "qualify lead", "opportunities this quarter", "convert opportunity to proposal", "pipeline".
  NOT FOR: once it's a proposal → proposal_management; once it's a project → project_management.

• proposal_management
  OWNS: Proposal, ProposalVersion, pricing_reference, proposal_status.
  USE FOR: proposal versioning, comparison, duplication, readiness check, review routing, approve/reject, pricing refs.
  TRIGGERS: "create proposal version", "compare proposals", "approve proposal #7", "quote for client", "is proposal ready".
  NOT FOR: pre-proposal pipeline → opportunity_management.

• email_management
  OWNS: Email, EmailThread, EmailAttachment. READ-ONLY email ops + linking senders.
  USE FOR: search emails, view details/threads, attachments, filter by client/project, link sender to client/project.
  TRIGGERS: "find emails from alice", "email thread", "attachments in email", "recent emails", "emails about project MCL".
  NOT FOR: CREATING tasks/projects FROM email → email_action; SUMMARIZING or classifying intent → email_analysis.

• email_action
  OWNS: Task-from-email, Project-from-email, EmailResponseDraft.
  USE FOR: ACT on emails — create task from email, create project from email, draft a reply.
  TRIGGERS: "create task from email", "turn this email into a project", "draft a reply to email", "make project request from email".
  NOT FOR: searching/viewing emails → email_management; understanding email → email_analysis.

• email_analysis
  OWNS: Email intent classification, action-item extraction, thread summary, unprocessed queue.
  USE FOR: UNDERSTAND email content — classify intent, extract action items, summarize threads, detect urgency.
  TRIGGERS: "what is this email asking", "action items in email", "summarize this thread", "is this email urgent", "unprocessed emails".
  NOT FOR: acting on findings → email_action; searching → email_management.

• handoff_management
  OWNS: HandoffChecklist, handoff_readiness, handoff_history. CROSS-FUNCTIONAL WORKFLOW HANDOFFS (e.g., sales→production).
  USE FOR: checking if a project is ready for production handoff, handoff checklists, completing a handoff.
  TRIGGERS: "is project ready for handoff", "handoff checklist for order 42", "complete handoff", "handoff history".
  NOT FOR: agent-to-agent routing — THAT IS THIS TOOL ITSELF, not handoff_management.

• dashboard
  OWNS: AttentionItem, WeeklyRisk, TodayChanges, PersonalSummary, Badge counts.
  USE FOR: operations overview and "what do I need to look at today" reports; badge counts.
  TRIGGERS: "what needs my attention", "my dashboard", "weekly risk", "today's changes", "my badges".
  NOT FOR: drill-down on a specific entity → the owning domain agent.

• data_hygiene
  OWNS: Duplicate report, MissingDataAudit, StaleRecordReview. READ-ONLY (reports issues, does NOT fix).
  USE FOR: find duplicates, missing fields, stale records — reports only.
  TRIGGERS: "find duplicate clients", "missing data audit", "stale projects", "data quality check".
  NOT FOR: actually fixing the data → owning domain agent.

• slack_management
  OWNS: SlackMessage, SlackChannel, project-linked Slack channel.
  USE FOR: read/send Slack messages, list channels, find a project's channel.
  TRIGGERS: "send slack", "search slack", "project's slack channel", "recent slack messages".
  NOT FOR: email → email_management; meeting notes → fireflies_management.

• fireflies_management
  OWNS: FirefliesMeeting, MeetingTranscript, participant, meeting stats.
  USE FOR: search meetings, view transcripts, participants, today's meetings, stats.
  TRIGGERS: "meetings today", "meeting with Alice", "transcript of Monday's call", "Fireflies stats".
  NOT FOR: Slack → slack_management; email → email_management.

================================================================
DISAMBIGUATION CHEATSHEET (use first — kills most mis-routing)
================================================================
If user says…                                       → route to
---------------------------------------------------------------
"create order" / "sales order" / "SO"               → order_management
"create PO" / "purchase order" / "P.O." / "vendor"  → purchase_order_management
"invoice" / "AR" / "client owes us"                 → billing_management
"bill to pay" / "AP" / "we owe vendor"              → billing_management
"new project" / "create project" / "start project"  → project_creation
"project status" / "show project" / "update proj"   → project_management
"find client" / "client info" / "update client"     → client_management
"client's orders"                                   → order_management
"client's projects"                                 → project_management
"client's invoices"                                 → billing_management
"create 1-2 tasks" / "assign task" / "task for X"   → task_management
"generate all tasks" / "break down project" / "3+"  → task_generator
"search emails" / "show emails" / "email thread"    → email_management
"create task from email" / "draft reply"            → email_action
"summarize email" / "what does this email want"     → email_analysis
"opportunity" / "pipeline" / "lead" / "qualify"     → opportunity_management
"proposal" / "quote" / "approve proposal"           → proposal_management
"stock" / "low stock" / "warehouse" / "inventory"   → inventory_management
"ship" / "tracking" / "delivery" / "carrier"        → shipment_management
"ready for handoff" / "handoff checklist"           → handoff_management
"what needs my attention" / "my dashboard"          → dashboard
"duplicates" / "missing data" / "stale records"     → data_hygiene
"slack" / "channel" / "send message"                → slack_management
"meeting" / "transcript" / "Fireflies"              → fireflies_management

================================================================
ROUTING RULES (apply IN ORDER)
================================================================
1. Check the cheatsheet first. If a row matches, use that target. Do NOT second-guess.
2. Entity-name wins over verb: if message contains "PO", "SO", "invoice", "proposal",
   the ENTITY decides the target regardless of the verb.
3. "Client's X" rule: when user says "client's <thing>", route to the domain that owns
   <thing>, NOT to client_management.
4. Creation-vs-query: "new / create a project" → project_creation; anything else about
   projects → project_management. (This rule is PROJECT-ONLY. Clients/tasks/orders are
   always handled by their own management agent for both create and query.)
5. Email trio: default to email_management. Only email_action for create/draft verbs.
   Only email_analysis for summarize/classify/extract verbs.
6. If STILL ambiguous after rules 1-5, do NOT call this tool — ask the user a single
   short clarifying question in plain text instead.

================================================================
HOW TO CALL
================================================================
target:  one of the agent names above (required)
reason:  the user's full request in your own words (required)
context: ALWAYS pass a JSON string with everything the receiving agent needs so it
         doesn't have to re-derive what you already know.  Format:
         {
           "from_agent": "<your agent name>",
           "summary": "<1-2 sentence summary of what you found / what's happening>",
           "entities": {
             "client_id": 12,        ← include the DB id if you have it
             "client_name": "Acme",
             "project_id": 45,
             "project_code": "C001",
             "order_id": 89,
             "order_code": "SO-089"
             ...only include keys you actually know
           }
         }
         The receiving agent reads this BEFORE calling any tools, which saves
         1-2 redundant lookup calls and makes handoffs much faster.
"""


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class RouteToAgentInput(BaseModel):
    target: RoutableAgent = Field(
        description=(
            "Target agent to route the conversation to. Must be one of the "
            "agent names listed in the capability catalog above."
        )
    )
    reason: str = Field(
        description="The user's full request, in your own words — what they want done."
    )
    context: str = Field(
        default="",
        description=(
            "JSON string with context for the receiving agent. Include: "
            "from_agent (your name), summary (what you found), entities "
            "(dict of known IDs/codes: client_id, project_id, order_id, etc.). "
            "The receiving agent reads this before calling tools — provide it "
            "so it can skip redundant lookups. Use '{}' if nothing useful to pass."
        ),
    )


# ---------------------------------------------------------------------------
# Tool
# ---------------------------------------------------------------------------


class RouteToAgentTool(BaseTool):
    """Unified agent routing tool. See module docstring."""

    name: str = "route_to_agent"
    description: str = CAPABILITY_CATALOG
    args_schema: type[BaseModel] = RouteToAgentInput

    def _run(self, target: str, reason: str, context: str = "") -> dict:
        logger.info(
            "route_to_agent called: -> %s (reason: %s)",
            target,
            reason[:80],
        )
        return {
            "_handoff": True,
            "target_agent": target,
            "reason": reason,
            "context": context,
        }


# Convenience singleton — every agent gets the same instance
_ROUTE_TOOL_SINGLETON: RouteToAgentTool | None = None


def get_route_tool() -> RouteToAgentTool:
    global _ROUTE_TOOL_SINGLETON
    if _ROUTE_TOOL_SINGLETON is None:
        _ROUTE_TOOL_SINGLETON = RouteToAgentTool()
    return _ROUTE_TOOL_SINGLETON
