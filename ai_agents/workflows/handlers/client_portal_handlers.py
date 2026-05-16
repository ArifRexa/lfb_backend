"""
Deterministic handlers for client-portal workflows.

Workflows:
  request_revision    — client requests revision on a project
  approve_deliverable — client approves a quote or proposal
"""

import logging

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# request_revision handlers
# ---------------------------------------------------------------------------

def resolve_project_for_revision(workflow_state: dict) -> dict:
    """
    Look up the project the client wants to revise.

    Reads: collected_entities.project_id or project_code
    Writes: draft_payload with project info and current status.
    """
    from project.models import Project
    from project.constants import ProjectStatusChoices
    from ai_agents.tools._scope import get_acting_user, is_client
    from ai_agents.services.client_permissions import tenant_owner_for

    entities = workflow_state.get("collected_entities", {})
    draft = workflow_state.get("draft_payload", {})

    project_id = entities.get("project_id")
    project_code = entities.get("project_code")

    try:
        if project_id:
            project = Project.objects.select_related("client").get(id=project_id)
        elif project_code:
            project = Project.objects.select_related("client").get(code__iexact=project_code)
        else:
            return {
                **workflow_state,
                "draft_payload": {
                    **draft,
                    "project_resolved": False,
                    "error": "Please specify which project you'd like to request a revision on.",
                },
            }
    except Project.DoesNotExist:
        return {
            **workflow_state,
            "draft_payload": {
                **draft,
                "project_resolved": False,
                "error": "Project not found. Please check the project code and try again.",
            },
        }

    # Scope check — client can only revise their own project
    user = get_acting_user()
    if user and is_client(user):
        effective_user = tenant_owner_for(user) or user
        if getattr(project, "client_id", None) != getattr(effective_user, "id", None):
            return {
                **workflow_state,
                "draft_payload": {
                    **draft,
                    "project_resolved": False,
                    "error": "That project isn't yours to revise.",
                },
            }

    revisable = {ProjectStatusChoices.REVIEW, ProjectStatusChoices.APPROVED}
    if project.status not in revisable:
        status_display = ProjectStatusChoices.get_display(project.status)
        return {
            **workflow_state,
            "draft_payload": {
                **draft,
                "project_resolved": False,
                "project_id": project.id,
                "project_code": project.code,
                "project_name": project.name,
                "current_status": project.status,
                "error": (
                    f"Project {project.code} is currently in '{status_display}' status. "
                    "Revision requests can only be made when the project is in Review or Approved status."
                ),
            },
        }

    return {
        **workflow_state,
        "draft_payload": {
            **draft,
            "project_resolved": True,
            "project_id": project.id,
            "project_code": project.code,
            "project_name": project.name,
            "current_status": project.status,
        },
    }


def execute_request_revision(workflow_state: dict) -> dict:
    """
    Submit the revision request via RequestRevisionTool.
    """
    from ai_agents.tools.client_write_tools import RequestRevisionTool

    draft = workflow_state.get("draft_payload", {})
    entities = workflow_state.get("collected_entities", {})

    project_id = draft.get("project_id") or entities.get("project_id")
    revision_notes = entities.get("revision_notes") or entities.get("notes") or ""

    if not project_id:
        return {**workflow_state, "execution_result": {"success": False, "error": "Project ID missing."}}
    if not revision_notes:
        return {**workflow_state, "execution_result": {"success": False, "error": "Revision notes are required."}}

    try:
        tool = RequestRevisionTool()
        result = tool._run(project_id=int(project_id), revision_notes=revision_notes)
    except Exception as exc:
        logger.exception("execute_request_revision failed")
        result = {"success": False, "error": str(exc)}

    return {**workflow_state, "execution_result": result}


# ---------------------------------------------------------------------------
# approve_deliverable handlers
# ---------------------------------------------------------------------------

def load_deliverable_for_approval(workflow_state: dict) -> dict:
    """
    Look up the quote or proposal the client wants to approve.

    Reads: collected_entities.deliverable_type ("quote" or "proposal"),
           collected_entities.deliverable_id
    Writes: draft_payload with item details for the HITL preview.
    """
    entities = workflow_state.get("collected_entities", {})
    draft = workflow_state.get("draft_payload", {})

    deliverable_type = (entities.get("deliverable_type") or "").lower().strip()
    deliverable_id = entities.get("deliverable_id")

    if not deliverable_type or not deliverable_id:
        return {
            **workflow_state,
            "draft_payload": {
                **draft,
                "deliverable_resolved": False,
                "error": "Please specify what you'd like to approve: a quote or a proposal, and which one.",
            },
        }

    try:
        if deliverable_type == "quote":
            from quoting.models import Quote, QuoteStatusChoices
            from ai_agents.tools._scope import get_acting_user, is_client
            from ai_agents.services.client_permissions import tenant_owner_for

            quote = Quote.objects.select_related("client").get(id=deliverable_id)

            user = get_acting_user()
            if user and is_client(user):
                effective_user = tenant_owner_for(user) or user
                if getattr(quote, "client_id", None) != getattr(effective_user, "id", None):
                    return {
                        **workflow_state,
                        "draft_payload": {**draft, "deliverable_resolved": False, "error": "That quote isn't yours."},
                    }

            approvable = {QuoteStatusChoices.SENT, QuoteStatusChoices.REVISION_REQUESTED}
            if quote.status not in approvable:
                return {
                    **workflow_state,
                    "draft_payload": {
                        **draft,
                        "deliverable_resolved": False,
                        "error": f"Quote is in '{quote.status}' status and cannot be approved right now.",
                    },
                }

            return {
                **workflow_state,
                "draft_payload": {
                    **draft,
                    "deliverable_resolved": True,
                    "deliverable_type": "quote",
                    "deliverable_id": quote.id,
                    "label": f"Quote {quote.code}",
                    "status": quote.status,
                    "total_amount": str(getattr(quote, "total_amount", "") or ""),
                },
            }

        elif deliverable_type == "proposal":
            from project.models import ProjectProposal
            from project.constants import ProjectProposalStatusChoices
            from ai_agents.tools._scope import get_acting_user, is_client
            from ai_agents.services.client_permissions import tenant_owner_for

            proposal = ProjectProposal.objects.select_related("client").get(id=deliverable_id)

            user = get_acting_user()
            if user and is_client(user):
                effective_user = tenant_owner_for(user) or user
                if getattr(proposal, "client_id", None) != getattr(effective_user, "id", None):
                    return {
                        **workflow_state,
                        "draft_payload": {**draft, "deliverable_resolved": False, "error": "That proposal isn't yours."},
                    }

            approvable = {
                ProjectProposalStatusChoices.SENT,
                ProjectProposalStatusChoices.PENDING,
                ProjectProposalStatusChoices.RE_SENT,
            }
            if proposal.status not in approvable:
                return {
                    **workflow_state,
                    "draft_payload": {
                        **draft,
                        "deliverable_resolved": False,
                        "error": f"Proposal is in '{proposal.status}' status and cannot be approved right now.",
                    },
                }

            return {
                **workflow_state,
                "draft_payload": {
                    **draft,
                    "deliverable_resolved": True,
                    "deliverable_type": "proposal",
                    "deliverable_id": proposal.id,
                    "label": f"Proposal #{proposal.id}",
                    "status": proposal.status,
                },
            }

        else:
            return {
                **workflow_state,
                "draft_payload": {
                    **draft,
                    "deliverable_resolved": False,
                    "error": f"Unknown deliverable type '{deliverable_type}'. Expected 'quote' or 'proposal'.",
                },
            }

    except Exception as exc:
        logger.exception("load_deliverable_for_approval failed")
        return {
            **workflow_state,
            "draft_payload": {**draft, "deliverable_resolved": False, "error": str(exc)},
        }


def execute_approve_deliverable(workflow_state: dict) -> dict:
    """
    Approve the quote or proposal using the appropriate client tool.
    """
    from ai_agents.tools.client_write_tools import ClientApproveQuoteTool, ClientApproveProposalTool

    draft = workflow_state.get("draft_payload", {})
    entities = workflow_state.get("collected_entities", {})

    deliverable_type = draft.get("deliverable_type") or entities.get("deliverable_type", "")
    deliverable_id = draft.get("deliverable_id") or entities.get("deliverable_id")
    notes = entities.get("notes") or entities.get("approval_notes") or ""

    if not deliverable_type or not deliverable_id:
        return {**workflow_state, "execution_result": {"success": False, "error": "Deliverable type and ID required."}}

    try:
        if deliverable_type == "quote":
            tool = ClientApproveQuoteTool()
            result = tool._run(quote_id=int(deliverable_id), notes=notes or None)
        elif deliverable_type == "proposal":
            tool = ClientApproveProposalTool()
            result = tool._run(proposal_id=int(deliverable_id), notes=notes or None)
        else:
            result = {"success": False, "error": f"Unknown deliverable type '{deliverable_type}'."}
    except Exception as exc:
        logger.exception("execute_approve_deliverable failed")
        result = {"success": False, "error": str(exc)}

    return {**workflow_state, "execution_result": result}
