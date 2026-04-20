"""
Proposal skills — runtime-only prompt modules loaded from the Obsidian vault.

A "skill" is a vault note under `skills/` (or tagged `skill` in frontmatter)
whose body is a guidance fragment the ProposalAgent can internalize for the
current conversation.

By design, nothing is persisted on `ProjectProposal` — selections live in the
LLM's in-conversation context only. If a selection needs to stick across
turns, the orchestrator state carries it; the business schema stays clean.

Frontmatter convention::

    ---
    title: Skill — Domain Merchandise
    skill_name: domain_merchandise       # machine key (required)
    category: domain                     # domain | length | tone | format
    applies_to: [merchandise, design, ...]   # proposal_types this skill fits
    tags: [skill, domain, merchandise]
    ---
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from ai_agents.vault.loader import VaultLoader, VaultNote


SKILL_TAG = "skill"
SKILLS_DIR_PREFIX = "skills/"


@dataclass
class Skill:
    name: str               # machine key, e.g. "domain_merchandise"
    title: str              # human-readable title
    category: str           # domain | length | tone | format | other
    applies_to: list[str] = field(default_factory=list)  # proposal types
    path: str = ""          # vault-relative path (for citation)
    body: str = ""          # prompt fragment the LLM should internalize

    def to_summary(self) -> dict:
        return {
            "skill_name": self.name,
            "title": self.title,
            "category": self.category,
            "applies_to": list(self.applies_to),
            "path": self.path,
            "body_preview": self.body[:300],
        }

    def to_full(self) -> dict:
        return {
            "skill_name": self.name,
            "title": self.title,
            "category": self.category,
            "applies_to": list(self.applies_to),
            "path": self.path,
            "body": self.body,
        }


def _note_is_skill(note: VaultNote) -> bool:
    if note.path.startswith(SKILLS_DIR_PREFIX):
        return True
    return SKILL_TAG in (note.tags or [])


def _skill_from_note(note: VaultNote) -> Skill:
    fm = note.frontmatter or {}
    skill_name = str(fm.get("skill_name") or "").strip()
    if not skill_name:
        # Fallback — derive from filename
        skill_name = note.path.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    applies = fm.get("applies_to") or []
    if isinstance(applies, str):
        applies = [s.strip() for s in applies.replace(",", " ").split() if s.strip()]
    return Skill(
        name=skill_name,
        title=note.title,
        category=str(fm.get("category") or "other"),
        applies_to=[str(a) for a in applies],
        path=note.path,
        body=note.body.strip(),
    )


def list_skills(
    proposal_type: str | None = None,
    category: str | None = None,
) -> list[Skill]:
    """Load all skill notes from the vault, optionally filtered.

    Results are cached by VaultLoader's mtime cache so repeat calls are cheap
    until a vault pull changes a file.
    """
    loader = VaultLoader.instance()
    skills: list[Skill] = []
    for note in loader.scan():
        if not _note_is_skill(note):
            continue
        skill = _skill_from_note(note)
        if category and skill.category != category:
            continue
        if proposal_type and skill.applies_to and proposal_type not in skill.applies_to:
            continue
        skills.append(skill)
    # Stable order: by category then name
    skills.sort(key=lambda s: (s.category, s.name))
    return skills


def get_skill(skill_name: str) -> Skill | None:
    for skill in list_skills():
        if skill.name == skill_name:
            return skill
    return None


def compose_skills_prompt(skills: Iterable[Skill]) -> str:
    """Concatenate skill bodies into a single prompt fragment.

    Agents call this after the user confirms which skills to apply for the
    current draft, then prepend the result to the system prompt for that turn.
    """
    parts: list[str] = []
    for skill in skills:
        if not skill.body:
            continue
        parts.append(
            f"[Skill: {skill.title} ({skill.path})]\n{skill.body}".strip()
        )
    return "\n\n---\n\n".join(parts)
