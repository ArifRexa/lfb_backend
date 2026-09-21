"""A9 — CreateOpportunityFromConversationTool for Bravo conversational intake."""

from __future__ import annotations

from typing import Any, Dict, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.services.opportunity_conversation_intake import assess_conversational_intake
from project.services.opportunity_intake import create_opportunity_from_intake


class CreateOpportunityFromConversationInput(BaseModel):
    client_id: int = Field(description="Resolved client user ID")
    title: str = Field(description="Short opportunity title")
    conversation_text: str = Field(
        default="",
        description="Raw conversation or markdown notes (stored in context_document)",
    )
    opportunity_type: str = Field(
        default="other",
        description="merchandise, design, production, restock, etc.",
    )
    scope_summary: str = Field(default="", description="Brief scope")
    urgency: str = Field(default="normal")
    vertical: str = Field(default="", description="Business vertical if known")
    source: str = Field(default="bravo_conversation")
    intake_answers: dict = Field(
        default_factory=dict,
        description="Structured follow-up Q&A (2-3 questions)",
    )
    estimated_budget: Optional[float] = Field(default=None)
    target_date: Optional[str] = Field(default=None, description="YYYY-MM-DD")
    estimated_project_hours: Optional[float] = Field(default=None)
    is_net_new: bool = Field(default=True)
    needs_proposal: bool = Field(default=True)
    notes: str = Field(default="")
    fireflies_meeting_id: Optional[int] = Field(default=None)


class CreateOpportunityFromConversationTool(BaseTool):
    """
    Create an opportunity from conversational intake (Michael paste / call summary).
    Requires HITL approval. Routes PM via Opportunity model (Jana merch, Caroline else).
    """

    name: str = "create_opportunity_from_conversation"
    description: str = """
    Create an opportunity after conversational intake is complete (client resolved,
    2-3 follow-ups answered). Pass client_id, title, inferred fields, and
    intake_answers. Stores conversation_text as context_document.
    """
    args_schema: Type[BaseModel] = CreateOpportunityFromConversationInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(self, **kwargs) -> Dict[str, Any]:
        conversation = kwargs.pop("conversation_text", "") or ""
        payload = dict(kwargs)
        if conversation and not payload.get("context_document"):
            payload["context_document"] = conversation
        if payload.get("source") == "":
            payload["source"] = "bravo_conversation"

        readiness = assess_conversational_intake(payload)
        if not readiness["ready"]:
            return {
                "success": False,
                "status": readiness["status"],
                "follow_up_questions": readiness["follow_up_questions"],
                "message": (
                    "Ask the user the follow-up questions before creating the opportunity."
                ),
            }
        return create_opportunity_from_intake(payload)
