"""
Read-only vault tools exposed to every Bravo agent.

All four tools are read-only — no HITL gate needed. They give agents factual
access to LFB's knowledge base (team, vendors, workflows, business rules,
decoration methods, pricing, voice).
"""
import logging
from typing import Any, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.vault import search as vault_search
from ai_agents.vault.loader import VaultLoader

logger = logging.getLogger(__name__)


# =============================================================================
# VAULT SEARCH
# =============================================================================


class VaultSearchInput(BaseModel):
    query: str = Field(description="Search query — names, keywords, or concepts")
    limit: int = Field(default=5, description="Max number of hits (1-20)")


class VaultSearchTool(BaseTool):
    name: str = "vault_search"
    description: str = (
        "Search LFB's internal knowledge vault (team members, vendors, workflows, "
        "business rules, decoration methods, pricing, voice guidelines). Returns a "
        "ranked list of matching notes with highlighted snippets. "
        "Use BEFORE saying 'I don't know' or 'I can't help' with anything about LFB's "
        "people, vendors, SOPs, or pricing — the answer is probably in the vault."
    )
    args_schema: Type[BaseModel] = VaultSearchInput

    def _run(self, query: str, limit: int = 5) -> dict[str, Any]:
        bounded_limit = min(max(int(limit), 1), 20)
        hits = vault_search.search(query=query, limit=bounded_limit)
        return {"query": query, "count": len(hits), "hits": hits}

    async def _arun(self, query: str, limit: int = 5) -> dict[str, Any]:
        return await sync_to_async(self._run)(query=query, limit=limit)


# =============================================================================
# VAULT READ NOTE
# =============================================================================


class VaultReadNoteInput(BaseModel):
    path: str = Field(description="Relative path of the note, e.g. 'team/mariel.md'")


class VaultReadNoteTool(BaseTool):
    name: str = "vault_read_note"
    description: str = (
        "Read the full content of a vault note by its relative path. Returns the "
        "frontmatter metadata and body. Typically called after vault_search to fetch "
        "details for one of the returned paths."
    )
    args_schema: Type[BaseModel] = VaultReadNoteInput

    def _run(self, path: str) -> dict[str, Any]:
        note = VaultLoader.instance().get_note(path)
        if note is None:
            return {"error": "note_not_found", "path": path}
        return {
            "path": note.path,
            "title": note.title,
            "frontmatter": note.frontmatter,
            "body": note.body,
            "tags": note.tags,
            "backlinks": note.backlinks,
        }

    async def _arun(self, path: str) -> dict[str, Any]:
        return await sync_to_async(self._run)(path=path)


# =============================================================================
# VAULT BACKLINKS
# =============================================================================


class VaultBacklinksInput(BaseModel):
    path: str = Field(description="Relative note path, e.g. 'vendors/blankstyle.md'")


class VaultBacklinksTool(BaseTool):
    name: str = "vault_backlinks"
    description: str = (
        "List all vault notes that link to the given note (wiki-style `[[...]]` links). "
        "Useful for finding what workflows or SOPs reference a vendor, team member, or "
        "business rule."
    )
    args_schema: Type[BaseModel] = VaultBacklinksInput

    def _run(self, path: str) -> dict[str, Any]:
        loader = VaultLoader.instance()
        target_norm = path.lower()
        target_stem = path.rsplit("/", 1)[-1].removesuffix(".md").lower()

        backlinks: list[str] = []
        for note in loader.scan():
            for link in note.backlinks:
                link_stem = link.rsplit("/", 1)[-1].removesuffix(".md").lower()
                if link.lower() == target_norm or link_stem == target_stem:
                    backlinks.append(note.path)
                    break
        return {"path": path, "count": len(backlinks), "backlinks": backlinks}

    async def _arun(self, path: str) -> dict[str, Any]:
        return await sync_to_async(self._run)(path=path)


# =============================================================================
# VAULT LIST BY TAG
# =============================================================================


class VaultListByTagInput(BaseModel):
    tag: str = Field(description="Tag name (with or without the leading #)")


class VaultListByTagTool(BaseTool):
    name: str = "vault_list_by_tag"
    description: str = (
        "List all vault notes tagged with a given tag. Useful for enumerating all "
        "vendor notes (tag=vendor), all workflow notes (tag=workflow), etc."
    )
    args_schema: Type[BaseModel] = VaultListByTagInput

    def _run(self, tag: str) -> dict[str, Any]:
        tag_norm = tag.lstrip("#").lower()
        loader = VaultLoader.instance()
        matches: list[dict[str, str]] = []
        for note in loader.scan():
            if any(t.lower() == tag_norm for t in note.tags):
                matches.append({"path": note.path, "title": note.title})
        return {"tag": tag_norm, "count": len(matches), "notes": matches}

    async def _arun(self, tag: str) -> dict[str, Any]:
        return await sync_to_async(self._run)(tag=tag)


# =============================================================================
# VAULT LIST RECENT
# =============================================================================


class VaultListRecentInput(BaseModel):
    days: int = Field(default=7, description="Look back N days (1-30)")
    limit: int = Field(default=20, description="Max notes to return (1-50)")


class VaultListRecentTool(BaseTool):
    name: str = "vault_list_recent"
    description: str = (
        "List vault notes modified in the last N days, sorted newest-first. "
        "Use when asked 'what's been updated this week', 'recent decisions', "
        "'what changed lately', or any question about recent vault activity."
    )
    args_schema: Type[BaseModel] = VaultListRecentInput

    def _run(self, days: int = 7, limit: int = 20) -> dict[str, Any]:
        import time

        days = min(max(int(days), 1), 30)
        limit = min(max(int(limit), 1), 50)
        cutoff = time.time() - (days * 86400)
        loader = VaultLoader.instance()
        notes = [n for n in loader.scan() if n.mtime >= cutoff]
        notes.sort(key=lambda n: -n.mtime)
        result = [
            {"path": n.path, "title": n.title, "tags": n.tags}
            for n in notes[:limit]
        ]
        return {"days": days, "count": len(result), "notes": result}

    async def _arun(self, days: int = 7, limit: int = 20) -> dict[str, Any]:
        return await sync_to_async(self._run)(days=days, limit=limit)
