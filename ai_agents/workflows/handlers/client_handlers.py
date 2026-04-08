"""
Deterministic handlers for the create_client and search_client workflows.

These are plain Python functions — no LLM calls, no async.
Each receives workflow_state dict and returns updated workflow_state dict.
"""

import logging

logger = logging.getLogger(__name__)


def check_duplicate_clients(workflow_state: dict) -> dict:
    """
    Check for existing clients with a similar name.

    DB query only — no LLM call.
    """
    from client.models import Client

    client_name = workflow_state.get("collected_entities", {}).get("client_name", "")
    if not client_name:
        return {
            **workflow_state,
            "draft_payload": {
                **workflow_state.get("draft_payload", {}),
                "duplicates": [],
                "duplicate_check": "no_name_provided",
            },
        }

    # Search for similar names (case-insensitive contains)
    existing = Client.objects.filter(
        name__icontains=client_name, is_active=True
    ).values("id", "name", "email", "company_name")[:5]

    duplicates = list(existing)

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "duplicates": duplicates,
            "duplicate_check": "found" if duplicates else "clear",
        },
    }


def build_client_preview(workflow_state: dict) -> dict:
    """
    Format a preview card from collected entities.

    No LLM — just data formatting.
    """
    entities = workflow_state.get("collected_entities", {})

    preview = {
        "name": entities.get("client_name", ""),
        "email": entities.get("contact_email", ""),
        "phone": entities.get("phone", ""),
        "company_name": entities.get("parent_company", ""),
        "address": entities.get("address", ""),
        "status": entities.get("status", "active"),
    }

    # Remove empty fields
    preview = {k: v for k, v in preview.items() if v}

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "preview": preview,
        },
    }


def execute_create_client(workflow_state: dict) -> dict:
    """
    Create the client user record directly.

    No LLM — direct DB operation.
    Clients are User objects with role=CLIENT, plus an optional ClientProfile.
    """
    from client.models import ClientProfile
    from user.models import User, UserRoleChoices

    payload = workflow_state.get("draft_payload", {}).get("preview", {})

    if not payload.get("name"):
        return {
            **workflow_state,
            "error": "Client name is required",
        }

    try:
        # Create the User with CLIENT role
        user = User(
            name=payload["name"],
            email=payload.get("email", ""),
            phone=payload.get("phone", ""),
            address=payload.get("address", ""),
            role=UserRoleChoices.CLIENT,
        )
        user.full_clean()
        user.save()

        # Create ClientProfile if any profile info provided (company_name, address, or website)
        company_name = payload.get("company_name", "")
        address = payload.get("address", "")
        website = payload.get("website", "")
        if company_name or address or website:
            ClientProfile.objects.create(
                user=user,
                company_name=company_name,
                address=address,
                website=website,
            )

        result = {
            "success": True,
            "client_id": user.id,
            "name": user.name,
            "email": user.email,
            "message": f"Client '{user.name}' created successfully.",
        }
    except Exception as e:
        logger.error("Failed to create client: %s", e)
        result = {"success": False, "error": str(e)}

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "result": result,
        },
    }


def execute_search_clients(workflow_state: dict) -> dict:
    """
    Execute a client search using the existing tool.

    No LLM — direct tool call.
    """
    from ai_agents.tools.client_tools import SearchClientsTool

    tool = SearchClientsTool()
    query = workflow_state.get("collected_entities", {}).get("query", "")

    result = tool._run(query=query)

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "search_results": result,
        },
    }
