"""
Proposal skill tools (Phase E5).

Runtime-only — skills live in the Obsidian vault under `skills/*.md`. The
agent queries them via these tools and internalizes the guidance for the
current conversation. Nothing persists on `ProjectProposal`.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field


# =============================================================================
# LIST AVAILABLE SKILLS
# =============================================================================


class ListAvailableSkillsInput(BaseModel):
    proposal_type: Optional[str] = Field(
        default=None,
        description="Filter to skills that apply to this proposal type "
        "(merchandise, design, print, branding, website, photography, other).",
    )
    category: Optional[str] = Field(
        default=None,
        description="Filter by skill category: domain | length | tone | format.",
    )


class ListAvailableSkillsTool(BaseTool):
    """List skill modules authored in the Obsidian vault under `skills/`.
    Read-only.

    Skills compose: pick at most one per category (one domain + one length is
    the common pairing). Call `get_skill_content` to read the full body.
    """

    name: str = "list_available_skills"
    description: str = (
        "List skill modules (domain / length / tone / format) authored in the "
        "Obsidian vault under skills/. Optionally filter by proposal_type or category. "
        "Skills are runtime-only prompt guidance — not stored on the proposal. Read-only."
    )
    args_schema: Type[BaseModel] = ListAvailableSkillsInput

    def _run(
        self,
        proposal_type: Optional[str] = None,
        category: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._list_sync(proposal_type, category)

    async def _arun(
        self,
        proposal_type: Optional[str] = None,
        category: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._list_sync)(proposal_type, category)

    def _list_sync(
        self,
        proposal_type: Optional[str],
        category: Optional[str],
    ) -> Dict[str, Any]:
        from ai_agents.services.proposal_skills import list_skills

        skills = list_skills(proposal_type=proposal_type, category=category)
        return {
            "count": len(skills),
            "filters": {
                "proposal_type": proposal_type,
                "category": category,
            },
            "skills": [s.to_summary() for s in skills],
            "note": (
                "Skills are runtime-only. To apply a skill to your draft, call "
                "get_skill_content(skill_name) and internalize the guidance for "
                "this conversation — no DB field is set."
            ),
        }


# =============================================================================
# GET SKILL CONTENT
# =============================================================================


class GetSkillContentInput(BaseModel):
    skill_name: str = Field(
        description="Machine skill_name from list_available_skills (e.g. 'domain_merchandise')"
    )


class GetSkillContentTool(BaseTool):
    """Read the full body of a vault skill so you can internalize its rules
    for the current draft. Read-only."""

    name: str = "get_skill_content"
    description: str = (
        "Get the full prompt body of a vault skill. Use this after "
        "list_available_skills to load the guidance you plan to apply. "
        "Internalize the rules inline; do not store the selection. Read-only."
    )
    args_schema: Type[BaseModel] = GetSkillContentInput

    def _run(self, skill_name: str) -> Dict[str, Any]:
        return self._get_sync(skill_name)

    async def _arun(self, skill_name: str) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(skill_name)

    def _get_sync(self, skill_name: str) -> Dict[str, Any]:
        from ai_agents.services.proposal_skills import get_skill

        skill = get_skill(skill_name)
        if skill is None:
            return {
                "error": f"Skill '{skill_name}' not found in vault. "
                "Call list_available_skills to see what's available."
            }
        return skill.to_full()
