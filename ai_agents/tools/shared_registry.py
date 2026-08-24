"""
Shared Tool Registry — commonly needed read-only tools available to any agent.

Instead of delegating to another agent just to look up a client or project,
agents can access these shared tools directly. This avoids unnecessary handoffs
for simple read operations.

Only READ-ONLY tools belong here. Write tools (create, update, delete) should
stay on their owning agent and use delegation for cross-agent writes.
"""

import logging
from langchain_core.tools import BaseTool

logger = logging.getLogger(__name__)

# Shared tools are instantiated once and reused across agents.
_shared_tools_cache: dict[str, BaseTool] | None = None


def _build_shared_tools() -> dict[str, BaseTool]:
    """Build the shared tool registry (lazy, cached)."""
    from ai_agents.tools import (
        SearchClientsTool,
        GetClientDetailsTool,
        SearchOrdersTool,
        GetOrderDetailsTool,
        SearchProjectsTool,
        GetProjectDetailsByIdTool,
        GetClientProjectsTool,
        SmartSearchTool,
        VaultSearchTool,
        VaultReadNoteTool,
        VaultBacklinksTool,
        VaultListByTagTool,
        VaultListRecentTool,
        GetUserChatSessionsTool,
        GetChatSessionMessagesTool,
        SearchTeamMembersTool,
    )
    from ai_agents.tools.interactive_tools import PresentInteractiveTool

    tools = [
        SmartSearchTool(),
        SearchClientsTool(),
        GetClientDetailsTool(),
        SearchOrdersTool(),
        GetOrderDetailsTool(),
        SearchProjectsTool(),
        GetProjectDetailsByIdTool(),
        GetClientProjectsTool(),
        # Vault tools — universal, available to every agent.
        VaultSearchTool(),
        VaultReadNoteTool(),
        VaultBacklinksTool(),
        VaultListByTagTool(),
        VaultListRecentTool(),
        # Chat history (staff-only — tools self-gate by role).
        GetUserChatSessionsTool(),
        GetChatSessionMessagesTool(),
        # Interactive UI presenter — universal, available to every agent.
        PresentInteractiveTool(),
        SearchTeamMembersTool(),
    ]
    return {t.name: t for t in tools}


# Tools available to every agent regardless of domain — vault is universal
# knowledge, unlike scoped client/project lookups.
UNIVERSAL_SHARED_TOOLS: list[str] = [
    "vault_search",
    "vault_read_note",
    "vault_backlinks",
    "vault_list_by_tag",
    "present_interactive",
    "search_team_members",
]


def get_shared_tools() -> dict[str, BaseTool]:
    """Get the shared tool registry (singleton)."""
    global _shared_tools_cache
    if _shared_tools_cache is None:
        _shared_tools_cache = _build_shared_tools()
    return _shared_tools_cache


def get_shared_tool(name: str) -> BaseTool | None:
    """Look up a single shared tool by name."""
    return get_shared_tools().get(name)


def get_shared_tools_for_agent(agent_name: str) -> list[BaseTool]:
    """
    Get the list of shared tools an agent should have access to,
    beyond its own tools. Only returns tools the agent doesn't already own.

    This is called during agent tool binding to extend the agent's tool set.
    """
    registry = get_shared_tools()

    # Define which shared tools each agent type should get.
    # Only add tools the agent doesn't already have in its own _get_tools().
    AGENT_SHARED_TOOLS: dict[str, list[str]] = {
        # Order agent needs client lookups (to find/verify clients for orders)
        "order_management": [
            "search_clients",
            "get_client_details",
            "get_client_projects",
        ],
        # Billing agent needs project and order lookups
        "billing_management": [
            "search_clients",
            "get_client_details",
            "search_orders",
            "get_order_details",
            "search_projects",
            "get_project_details_by_id",
        ],
        # Purchase order agent needs client and project lookups
        "purchase_order_management": [
            "search_clients",
            "get_client_details",
            "search_projects",
            "get_project_details_by_id",
        ],
        # Shipment agent needs order and client lookups
        "shipment_management": [
            "search_clients",
            "get_client_details",
            "search_orders",
            "get_order_details",
        ],
        # Opportunity agent needs client lookups
        "opportunity_management": [
            "search_clients",
            "get_client_details",
        ],
        # Proposal agent needs client and project lookups
        "proposal_management": [
            "search_clients",
            "get_client_details",
            "search_projects",
            "get_project_details_by_id",
        ],
        # Email action agent needs client and project lookups
        "email_action": [
            "search_clients",
            "get_client_details",
            "search_projects",
            "get_project_details_by_id",
        ],
        # Handoff agent needs everything for readiness checks
        "handoff_management": [
            "search_clients",
            "get_client_details",
            "search_orders",
            "get_order_details",
            "search_projects",
            "get_project_details_by_id",
        ],
        # Task management needs project lookups
        "task_management": [
            "search_clients",
            "get_client_details",
            "search_projects",
            "get_project_details_by_id",
        ],
        # Project management needs client lookups
        "project_management": [
            "search_clients",
            "get_client_details",
            # Staff lookup of another user's Bravo chat history.
            "get_user_chat_sessions",
            "get_chat_session_messages",
        ],
        # Dashboard agent reviews ops state for Owners / PMs — give it the
        # chat-history read tools so they can ask "show me Sarah's recent chats".
        "dashboard": [
            "get_user_chat_sessions",
            "get_chat_session_messages",
        ],
    }

    # Every agent gets the universal (vault) tools, plus its scoped read tools.
    # Dedupe while preserving order in case a key is listed in both.
    scoped = AGENT_SHARED_TOOLS.get(agent_name, [])
    tool_names = list(dict.fromkeys(UNIVERSAL_SHARED_TOOLS + scoped))
    return [registry[name] for name in tool_names if name in registry]
