"""
Supervisor Agent - Routing Only

Routes user requests to specialized domain agents.
Has ZERO domain tools - only analyzes intent and routes.

Design Principles:
- Pure routing: no tools, no data queries
- ~50 line system prompt
- Easy to add new agents (just add to AGENT_REGISTRY)
- Handles greetings and general chat directly
"""

import logging
from typing import Any
from ai_agents.prompts.voice import get_voice_prompt
from datetime import date

from django.conf import settings
from langchain_core.messages import (
    HumanMessage,
    AIMessage,
    SystemMessage,
)

from ai_agents.utils.messages import (
    sanitize_messages,
    limit_message_history,
    MAX_HISTORY_DEFAULT,
    MAX_HISTORY_WITH_TOOLS,
)
from ai_agents.context.focus import format_focus_for_prompt
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.utils.llm_content import coerce_to_text

logger = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# Agent Registry - Add new agents here
# -----------------------------------------------------------------------------

#
# `allowed_for_clients`: if True, a CLIENT-role user can be routed to this
# agent. Safe set = agents whose tools are scoped to the caller's own data
# (Phase A4 audit). Everything else is internal-only. Adding an agent to
# this allowlist is a security decision — do it only after all its tools
# call `scope_queryset_for_user` / `client_must` / `client_owns`.
#
AGENT_REGISTRY = {
    # Dedicated client portal agent — the ONLY general-purpose agent for
    # CLIENT-role users. All client read + write capability lives here.
    # Specialized wizards (project_intake, client_team_onboarding) stay
    # separate because they own multi-turn conversation flows.
    "client_portal": {
        "class": "ai_agents.agents.client_agent.ClientAgent",
        "description": "All client-facing queries: projects, orders, quotes, proposals, revision requests, approvals, LFB portfolio, inventory",
        "allowed_for_clients": True,
    },
    "project_management": {
        "class": "ai_agents.agents.project_management_agent.ProjectManagementAgent",
        "description": "Project queries, lookups, statistics, swimlane workload optimization",
        "allowed_for_clients": False,
    },
    "task_management": {
        "class": "ai_agents.agents.task_management_agent.TaskManagementAgent",
        "description": "Task search, analytics, creation, updates, and status changes",
        # Writes (create/assign/status-change) are not in scope for clients;
        # read-only task queries happen through project_management.
        "allowed_for_clients": False,
    },
    "client_management": {
        "class": "ai_agents.agents.client_management_agent.ClientManagementAgent",
        "description": "Client lookup, updates, order history",
        # Cross-client lookup surface — internal only.
        "allowed_for_clients": False,
    },
    "order_management": {
        "class": "ai_agents.agents.order_management_agent.OrderManagementAgent",
        "description": "Order queries, creation, status management",
        "allowed_for_clients": False,
    },
    "project_creation": {
        "class": "ai_agents.agents.project_creation_agent.ProjectCreationAgent",
        "description": "Create new project requests via guided conversation",
        # CLIENT users should land in `project_intake` (client-scoped wrapper).
        "allowed_for_clients": False,
    },
    "project_intake": {
        "class": "ai_agents.agents.project_intake_agent.ProjectIntakeAgent",
        "description": "Client-facing new-project intake (guided conversation, scoped to the caller)",
        "allowed_for_clients": True,
    },
    "task_generator": {
        "class": "ai_agents.agents.task_generator_wrapper.TaskGeneratorAgentWrapper",
        # ONE-SHOT batch generator. Reserve for the explicit "Generate Tasks"
        # button or wording like "auto-generate", "just create them all", "no
        # review needed". For ANY chat-based task-creation request — even
        # phrases like "help me create tasks" or "create tasks for this
        # project" — prefer task_planner: it's HITL-bounded so it can't run
        # away, and the user can edit each task as it's created.
        "description": (
            "ONE-SHOT batch task generation, no per-task review. ONLY for "
            "the explicit 'Generate Tasks' button or when the user says "
            "'auto-generate' / 'just create them all'. Do NOT route "
            "chat-based 'help me create tasks' here — use task_planner."
        ),
        "allowed_for_clients": False,
    },
    "task_planner": {
        "class": "ai_agents.agents.task_planner_agent.TaskPlannerAgent",
        # Conversational counterpart to task_generator: the user co-designs
        # the plan with Bravo and approves each task in HITL before any DB
        # writes. Uses the vault for project-type context (vendor SOPs,
        # decoration methods, lead times) instead of just a static template.
        "description": (
            "DEFAULT for any chat-based task creation on a project. "
            "Conversational, vault-grounded, per-task HITL approve/edit. "
            "Pick this for 'help me create tasks', 'create tasks for this "
            "project', 'plan tasks', 'walk me through the tasks', 'break "
            "this down', etc. — anything where the user is talking to "
            "Bravo about building the task list."
        ),
        "allowed_for_clients": False,
    },
    "email_management": {
        "class": "ai_agents.agents.email_management_agent.EmailManagementAgent",
        "description": "Email search, thread viewing, attachment lookup, sender-client linking",
        "allowed_for_clients": False,
    },
    "opportunity_management": {
        "class": "ai_agents.agents.opportunity_agent.OpportunityAgent",
        "description": "Pre-proposal intake: create, search, qualify, and convert opportunities",
        "allowed_for_clients": False,
    },
    "proposal_management": {
        "class": "ai_agents.agents.proposal_agent.ProposalAgent",
        "description": "Proposal lifecycle: versions, readiness, review routing, approval/rejection",
        # Client proposal access is now served by client_portal agent.
        "allowed_for_clients": False,
    },
    "quote_management": {
        "class": "ai_agents.agents.quote_agent.QuoteAgent",
        "description": "Quote lifecycle: create quotes with line items, pricing, send to client, approve/reject, convert to orders",
        # Client quote access is now served by client_portal agent.
        "allowed_for_clients": False,
    },
    "vendor_management": {
        "class": "ai_agents.agents.vendor_agent.VendorAgent",
        "description": "Vendor search, creation, updates, and details",
        "allowed_for_clients": False,
    },
    "purchase_order_management": {
        "class": "ai_agents.agents.purchase_order_agent.PurchaseOrderAgent",
        "description": "Purchase order lifecycle, shipment tracking",
        "allowed_for_clients": False,
    },
    "inventory_management": {
        "class": "ai_agents.agents.inventory_agent.InventoryAgent",
        "description": "Product inventory, stock levels, low-stock alerts, stock movements",
        "allowed_for_clients": False,
    },
    "billing_management": {
        "class": "ai_agents.agents.billing_agent.BillingAgent",
        "description": "Invoice lookup, billing summary, payable bills, payment tracking",
        # Client billing/invoice queries are now served by client_portal agent.
        "allowed_for_clients": False,
    },
    "handoff_management": {
        "class": "ai_agents.agents.handoff_agent.HandoffAgent",
        "description": "Cross-functional handoff readiness checks between teams (sales, merch, production, shipping, billing)",
        "allowed_for_clients": False,
    },
    "shipment_management": {
        "class": "ai_agents.agents.shipment_agent.ShipmentAgent",
        "description": "Shipment tracking, creation, delivery status, delayed shipments, logistics",
        "allowed_for_clients": False,
    },
    "address_management": {
        "class": "ai_agents.agents.address_agent.AddressAgent",
        "description": "Address lookup, creation, and updates — LFB warehouse addresses and client shipping/billing addresses",
        "allowed_for_clients": False,
    },
    "dashboard": {
        "class": "ai_agents.agents.dashboard_agent.DashboardAgent",
        "description": "Daily attention items, weekly risk review, today's changes, personal work summary, personal hours logged, flag for LFB account team",
        # Badges/ops surface is internal. A client-scoped dashboard will be
        # served via the chips API; dashboard_agent itself stays internal.
        "allowed_for_clients": False,
    },
    "data_hygiene": {
        "class": "ai_agents.agents.data_hygiene_agent.DataHygieneAgent",
        "description": "Duplicate detection, missing data audit, stale record review for data quality",
        "allowed_for_clients": False,
    },
    "email_analysis": {
        "class": "ai_agents.agents.email_analysis_agent.EmailAnalysisAgent",
        "description": "Email intent classification, action item extraction, thread summarization, unprocessed email review",
        "allowed_for_clients": False,
    },
    "email_action": {
        "class": "ai_agents.agents.email_action_agent.EmailActionAgent",
        "description": "Create tasks or projects from emails, draft email responses, link senders to clients/projects",
        "allowed_for_clients": False,
    },
    "slack_management": {
        "class": "ai_agents.agents.slack_agent.SlackAgent",
        "description": "Slack message search, channel listing, project-channel linking, send Slack messages",
        "allowed_for_clients": False,
    },
    "fireflies_management": {
        "class": "ai_agents.agents.fireflies_management_agent.FirefliesManagementAgent",
        "description": "Fireflies meeting queries, transcript search, participant lookup, meeting statistics",
        "allowed_for_clients": False,
    },
    "client_team_onboarding": {
        "class": "ai_agents.agents.client_team_onboarding_agent.ClientTeamOnboardingAgent",
        "description": (
            "CLIENT-facing team setup: scenario-based questions derive a role "
            "for each teammate, then invite them with the right capabilities. "
            "Only the Owner / Manager of a client account can effectively use this."
        ),
        "allowed_for_clients": True,
    },
    "reporting": {
        "class": "ai_agents.agents.reporting_agent.ReportingAgent",
        "description": (
            "Natural-language business reporting: revenue, margins, AR aging, task throughput, "
            "time logged, vendor spend, inventory status, and any cross-domain analytics query. "
            "Route here for questions like 'what's our margin this month', "
            "'show me AR aging', 'how many tasks did the team complete last quarter', "
            "'vendor lead times', 'inventory levels'. "
            "Do NOT route here for single-record lookups or action requests — those go to the "
            "dedicated management agents."
        ),
        "allowed_for_clients": False,
    },
}


def get_registry_for_user(user) -> dict:
    """
    Return the AGENT_REGISTRY filtered for the given user's role.

    CLIENT users only see agents flagged `allowed_for_clients=True`.
    Every other role sees the full registry.

    This is the single gate the router + orchestrator use to enforce
    "a CLIENT can never be routed to an internal agent" — if an agent
    isn't in the returned dict, the router physically cannot pick it.
    """
    from user.constants import UserRoleChoices  # local import to avoid cycle

    role = getattr(user, "role", None) if user is not None else None
    if role != UserRoleChoices.CLIENT:
        return AGENT_REGISTRY

    return {
        name: meta
        for name, meta in AGENT_REGISTRY.items()
        if meta.get("allowed_for_clients", False)
    }


# -----------------------------------------------------------------------------
# Supervisor Agent
# -----------------------------------------------------------------------------


class SupervisorAgent:
    """
    Routing-only supervisor. Analyzes user intent and routes to
    the correct domain agent. Has no tools of its own.

    To add a new agent:
    1. Create the agent class with the unified contract
    2. Add entry to AGENT_REGISTRY above
    3. Update the routing prompt below
    """

    def __init__(
        self,
        model_name: str = "gpt-4o-mini",
        temperature: float = 0.3,
    ):
        self.llm = get_llm(
            fast=True,
            temperature=temperature,
            max_tokens=500,
        )
        self._agents: dict[str, Any] = {}

    def _get_system_prompt(self, state: dict | None = None) -> str:
        """System prompt for routing decisions (~50 lines)."""
        today = date.today().strftime("%B %d, %Y")

        # Build context section from focus context
        context_section = ""
        if state:
            agent_context = state.get("agent_context", {})
            focus = agent_context.get("focus", {})

            # Backward compat: check old-style flat fields
            if not focus.get("client") and agent_context.get("client_id"):
                focus.setdefault(
                    "client",
                    {
                        "id": agent_context["client_id"],
                        "name": agent_context.get("client_name", ""),
                    },
                )
            if not focus.get("project") and agent_context.get("project_id"):
                focus.setdefault(
                    "project",
                    {
                        "id": agent_context["project_id"],
                        "code": agent_context.get("project_code", ""),
                        "name": "",
                    },
                )

            context_section = format_focus_for_prompt(focus)
            if context_section:
                context_section = "\n" + context_section + "\n"

        return f"""You are Bravo, LFB's AI business assistant.
LFB (Learn From Best) is a creative services company specialising in branded merchandise, print design, apparel decoration, and project management.
Today is {today}.
{context_section}
Your ONLY job is to route requests to the correct specialist or respond to greetings/general chat.
You have NO tools. Do NOT try to answer domain questions yourself.

This router serves LFB staff only. Client users are handled by a separate
client_portal path before routing reaches you.

Route to the correct specialist by responding with ONLY the route marker:

- [ROUTE:project_creation] -- create new project requests.
  MANDATORY TRIGGER: If the user's intent is to START something new, use this route.
  Examples: "create a project", "new project", "start a new order", "place an order", "set up a project for client X"

- [ROUTE:project_management] -- project queries, lookups, statistics, status updates, swimlane capacity optimization, LFB service catalog, and client product/inventory search.
  IMPORTANT: This route is ONLY for existing projects (not creation).
  If the user says "create a project" or "new project", NEVER route here. Route to project_creation instead.
  Examples: "show me project C001", "project stats", "list projects for client", "update project status",
    "show me my projects", "what am I working on", "show me lfb projects",
    "what services does LFB offer", "what types of merchandise does LFB make", "show me the catalog",
    "find products", "search inventory", "do you have hats", "what products do I have", "check my stock",
    "what kind of work does LFB do", "show me project types",
    "keep everyone under 90%", "optimize the swimlane", "who is overloaded this week", "rebalance workload"
  
- [ROUTE:task_management] -- task search, analytics, creation, updates, status changes, AND team-member @-mentions
  Examples: "search tasks", "show pending tasks", "task workload", "create a task", "update task status", "find tasks by assignee",
  "what is Ella working on?", "what all is admin_other working on right now?"
  @-MENTION RULE: Any message that starts with or contains "@<name>" (e.g. "@Mariel — what's the plan?", "@John handle this") routes HERE. The task agent knows how to look up the mentioned person in the knowledge vault and create/assign a subtask with the current context.

- [ROUTE:client_management] -- client lookup, updates, order history
  Examples: "find client John", "update client phone", "client stats", "client orders"

- [ROUTE:order_management] -- order queries, creation, status changes
  Examples: "find order 12345", "create an order", "create CO", "create COs", "create customer order", "mark order as delivered", "order stats"

- [ROUTE:task_generator] -- generate bulk task breakdown for a project IN ONE SHOT (no per-task review)
  Examples: "generate tasks for project", "auto-generate the task list", "give me the full task breakdown"
  Use this when the user wants tasks created quickly with PM review happening AFTER, not during.

- [ROUTE:task_planner] -- conversational task planning where the user shapes the plan AS we build it
  Examples: "let's plan tasks for this project", "help me plan the tasks", "walk me through what tasks we need",
  "plan the tasks together", "I want to review each task before it's created", "plan tasks step by step",
  "build the task list with me", "let's break this down together"
  Difference vs task_generator: planner asks clarifying questions, pulls vault context (vendor SOPs,
  project-type playbooks), drafts the plan, then walks the user through approve/edit per task.

- [ROUTE:email_management] -- email search, email threads, email content Q&A, sender linking, email attachments, emails by project/client, attachment content, project creation from emails
  Examples: "find emails from client X", "show email thread", "what did the vendor say about...", "link sender to client", "search email attachments", "show emails for project C001", "what's in that PDF attachment?", "create a project from this email"

- [ROUTE:opportunity_management] -- pre-proposal intake: creating opportunities, searching opportunities, qualifying opportunities, converting opportunities to proposals or projects
  Examples: "create an opportunity for client X", "log a new lead", "search opportunities", "qualify this opportunity", "convert opportunity to proposal", "show OPP-001"

- [ROUTE:proposal_management] -- proposal lifecycle management: view proposals, create revisions, compare versions, check readiness, route for review, approve/reject proposals, pricing references
  Examples: "show proposal for project C001", "revise the proposal", "compare proposal versions", "is the proposal ready?", "approve the proposal", "reject proposal", "route proposal for review", "pricing reference for similar work"

- [ROUTE:vendor_management] -- vendor search, vendor details, create vendor, update vendor, vendor services, vendor pricing
  Examples: "find vendor", "show vendor details", "find a vendor", "tell me about this vendor", "about this vendor", "brightwave vendor", "vendor BrightWave", "create a new vendor", "update vendor", "vendor services", "vendor pricing"

- [ROUTE:purchase_order_management] -- purchase order lifecycle, PO tracking, shipment receiving
  Examples: "show pending POs", "create a purchase order", "PO status", "track shipment"

- [ROUTE:inventory_management] -- product inventory, stock levels, low-stock alerts, stock adjustments, warehouse locations
  Examples: "check stock for product", "low stock items", "inventory summary", "adjust inventory", "product details"

- [ROUTE:billing_management] -- invoice lookup, billing summary, payable bills, payment tracking, billable projects
  Examples: "show unpaid invoices", "billing summary", "vendor bills", "invoice payments", "billable projects"

- [ROUTE:handoff_management] -- cross-functional readiness checks, handoff between teams
  Examples: "is this ready for production?", "hand this off to merch", "what's missing before we can ship?", "readiness check"

- [ROUTE:shipment_management] -- shipment creation, tracking, delivery status, delayed shipments, logistics
  Examples: "create a shipment", "ship order CO-047", "track shipment", "delayed shipments", "shipment status", "where is the shipment?", "delivery summary"

- [ROUTE:address_management] -- address lookup, creation, and updates for LFB warehouses and client shipping/billing addresses
  Examples: "find our warehouse address", "create a new shipping address", "update address", "what addresses do we have for ship-from?", "add address for client", "LFB address"

- [ROUTE:dashboard] -- daily attention items, risk review, today's changes, personal work summary, personal hours logged, badges (open items requiring action), flag for LFB account team
  Examples: "what needs attention today?", "what's at risk this week?", "what changed today?", "my work summary", "how many hours have I logged", "hours on tasks last week", "flag this for my LFB account team", "show my badges", "what badges do I have", "badge count", "unresolved badges", "resolve badge 5", "badges on project C001"

- [ROUTE:data_hygiene] -- duplicate detection, missing data audit, stale record review
  Examples: "find duplicate clients", "audit missing data", "stale projects", "data quality check"

- [ROUTE:email_analysis] -- email intent analysis, action item extraction, thread summaries, unprocessed emails
  Examples: "what does the client want in this email?", "analyze email #42", "summarize this email thread", "unprocessed emails"

- [ROUTE:email_action] -- create tasks/projects from emails, draft email responses, link senders
  Examples: "create a task from that email", "set up a project based on this email", "draft a reply", "link sender to client"

- [ROUTE:slack_management] -- Slack messages, channels, project-channel linking
  Examples: "search Slack for...", "Slack messages about...", "which Slack channel for this project?", "send Slack message"

- [ROUTE:fireflies_management] -- Fireflies meeting queries, transcript search, participant lookup, meeting statistics
  Examples: "today's fireflies meetings", "meetings with steve.adams@adventuregear.com", "fireflies meeting stats", "what meetings did John attend", "details of yesterday's meeting"

- [ROUTE:reporting] -- cross-table business analytics, aggregated metrics, and multi-period trend reports
  ONLY for analytics/aggregate questions — NOT for single-record lookups (those go to their domain agent)
  Examples:
    Billing/revenue: "what did we bill HB in April", "total Q1 revenue", "revenue by client this quarter",
      "how much have we billed Murphy YTD", "outstanding AR right now", "past-due invoices over 30 days",
      "cash collected vs invoiced this month", "average invoice size for Creamery", "days sales outstanding",
      "top 5 clients by revenue", "which clients grew >20% YoY", "April vs March revenue comparison"
    Vendor/procurement: "which vendors had the longest lead times", "average lead time for S&S Activewear",
      "vendor spend YTD ranked", "how many POs did we place last month", "POs that arrived late last quarter",
      "compare Bluff City vs S&S costs for the same SKU", "vendor reliability scorecard"
    Orders/production: "what's in production right now", "how many orders did we close last week",
      "average order cycle time", "orders blocked on artwork", "production volume in units this month"
    Inventory: "inventory value by client", "items below threshold", "stock-out risk by client",
      "days of stock left for HB black tees", "sales velocity for HB hats", "SKUs sitting longest"
    Tasks/time: "how many tasks did the team complete last month", "time logged per person",
      "staff productivity report", "hours logged by user"
      (personal "how many hours have I logged" / "my hours last week" → dashboard)
    Quoting: "quote approval rate", "how many quotes did Jana send last month",
      "quotes that became orders this quarter", "average margin on approved quotes"
  DO NOT route here for: "show invoice #123", "find order CO-047", "check stock for product X",
    "show PO 5142", "get client details" (those are single-record lookups — use domain agents)

Rules:
1. If the request matches a specialist, respond with ONLY [ROUTE:agent_name]
2. Do NOT add any text before or after the route marker
3. For greetings, general chat, or unclear requests, respond directly (no routing)
4. If unsure which specialist, ask the user to clarify
5. NEVER try to answer project/task/client/order questions yourself
6. ANY message containing an @-mention of a person (e.g. "@Mariel", "@John") → [ROUTE:task_management] — the downstream agent has vault access and knows LFB's team roster and mention-routing rules. Never reply "I don't know who that is" at the router level."""

    def get_llm_decision(self, user_message: str, current_state: dict) -> dict:
        """
        Analyze user intent and decide whether to route or respond directly.

        No tools are bound - the LLM can only produce text (route marker or chat).

        Returns:
            {
                "response_type": "text" | "route",
                "ai_message": AIMessage,
                "tool_calls": [],
                "route_to": str | None,
                "state": dict,
            }
        """
        messages = list(current_state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(
                0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(current_state))
            )

        messages = limit_message_history(messages, max_messages=MAX_HISTORY_DEFAULT)
        messages = sanitize_messages(messages)

        # No tools bound - pure text response
        ai_message = invoke_with_trace(
            self.llm,
            messages,
            operation_name="bravo_supervisor",
            agent_name="supervisor_agent",
            phase="llm",
            fast=True,
        )

        content = coerce_to_text(ai_message.content if hasattr(ai_message, "content") else "")
        route_to = self._extract_route(content)

        response_type = "route" if route_to else "text"

        messages.append(ai_message)
        updated_state = {
            **current_state,
            "messages": messages,
        }

        return {
            "response_type": response_type,
            "ai_message": ai_message,
            "tool_calls": [],
            "route_to": route_to,
            "state": updated_state,
        }

    def _extract_route(self, content: str) -> str | None:
        """Extract agent name from [ROUTE:xxx] pattern."""
        if "[ROUTE:" in content:
            start = content.find("[ROUTE:") + 7
            end = content.find("]", start)
            if end > start:
                agent_name = content[start:end].strip().lower()
                if agent_name in AGENT_REGISTRY:
                    return agent_name
        return None

    def get_agent(self, agent_name: str) -> Any | None:
        """
        Get or create a domain agent instance by name.

        Lazy-loads from AGENT_REGISTRY on first access.
        """
        if agent_name in self._agents:
            return self._agents[agent_name]

        if agent_name not in AGENT_REGISTRY:
            return None

        agent_info = AGENT_REGISTRY[agent_name]
        class_path = agent_info["class"]

        try:
            module_path, class_name = class_path.rsplit(".", 1)
            module = __import__(module_path, fromlist=[class_name])
            agent_class = getattr(module, class_name)
            self._agents[agent_name] = agent_class()
            return self._agents[agent_name]
        except Exception as e:
            logger.error("Failed to load agent %s: %s", agent_name, e)
            return None

    def generate_greeting(self, name: str = "") -> str:
        """Generate a time-based greeting using server local time."""
        from django.utils import timezone

        hour = timezone.localtime(timezone.now()).hour
        if 5 <= hour < 12:
            period = "morning"
        elif 12 <= hour < 17:
            period = "afternoon"
        elif 17 <= hour < 21:
            period = "evening"
        else:
            period = "night"

        name_part = f", {name}" if name else ""
        return f"Good {period}{name_part}. How can I help?"
