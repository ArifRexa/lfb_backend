"""
Quoting Proposal Content Tools.

Read and update the content of quoting.Proposal (html_design / json_design)
in a token-optimized way — extracts only text content from GrapesJS JSON,
not full HTML/JSON.

GrapesJS text structure:
  Text content lives in child components with type="textnode", not in parent content fields.
  Structure: pages[0].frames[0].component.components[] (deeply nested)
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import client_must, get_acting_user, is_client

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# GrapesJS helpers
# ---------------------------------------------------------------------------

def _get_root_components(json_design: dict) -> list:
    """Get the top-level components from a GrapesJS JSON design."""
    try:
        pages = json_design.get("pages", [])
        if pages:
            frame = pages[0].get("frames", [])
            if frame:
                component = frame[0].get("component", {})
                return component.get("components", [])
    except (AttributeError, TypeError, IndexError):
        pass
    return []


def _extract_text_from_node(node: Any) -> str:
    """Extract all text content from a GrapesJS node (including textnode children)."""
    if not isinstance(node, dict):
        return ""

    # Direct content field
    direct = node.get("content", "")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()

    # Collect text from textnode children
    texts = []
    children = node.get("components", [])
    if isinstance(children, list):
        for child in children:
            if isinstance(child, dict):
                if child.get("type") == "textnode":
                    t = child.get("content", "")
                    if isinstance(t, str) and t.strip():
                        texts.append(t.strip())
                else:
                    # Recurse into non-textnode children
                    sub = _extract_text_from_node(child)
                    if sub:
                        texts.append(sub)
    elif isinstance(children, dict):
        sub = _extract_text_from_node(children)
        if sub:
            texts.append(sub)

    return " ".join(texts)


def _walk_extract(node: Any, path: str = "") -> List[dict]:
    """
    Walk a GrapesJS component tree and extract text content.
    Returns a flat list of {section, tag, id, content} for each text element.
    """
    results = []

    if isinstance(node, dict):
        tag = node.get("tagName", node.get("type", ""))
        attrs = node.get("attributes", {})
        comp_id = attrs.get("id", "")

        # Extract text from this node (handles textnode children)
        text = _extract_text_from_node(node)
        if text:
            results.append({
                "tag": tag,
                "id": comp_id,
                "content": text,
            })

        # Recurse into children
        children = node.get("components", [])
        if isinstance(children, list):
            for i, child in enumerate(children):
                child_path = f"{path}/{tag}[{i}]" if path else f"{tag}[{i}]"
                results.extend(_walk_extract(child, child_path))
        elif isinstance(children, dict):
            results.extend(_walk_extract(children, f"{path}/{tag}"))

    elif isinstance(node, list):
        for i, item in enumerate(node):
            results.extend(_walk_extract(item, f"{path}[{i}]"))

    return results


def _detect_section(node: dict, path: str, depth: int = 0) -> str:
    """Detect which section a node belongs to based on attributes, path, and position."""
    attrs = node.get("attributes", {})
    path_lower = path.lower()

    # Check data attributes first
    for key, val in attrs.items():
        if isinstance(val, str):
            val_lower = val.lower()
            if "hero" in val_lower or "banner" in val_lower:
                return "hero"
            if "intro" in val_lower or "letter" in val_lower:
                return "intro_letter"
            if "opportunity" in val_lower:
                return "opportunity"
            if "approach" in val_lower or "methodology" in val_lower:
                return "approach"
            if "pricing" in val_lower or "investment" in val_lower or "quote" in val_lower:
                return "pricing"
            if "terms" in val_lower or "condition" in val_lower:
                return "terms"
            if "footer" in val_lower:
                return "footer"

    # Check path hints
    if "hero" in path_lower or "banner" in path_lower:
        return "hero"
    if "intro" in path_lower or "letter" in path_lower:
        return "intro_letter"
    if "opportunity" in path_lower:
        return "opportunity"
    if "approach" in path_lower:
        return "approach"
    if "pricing" in path_lower or "investment" in path_lower or "quote-section" in path_lower:
        return "pricing"
    if "terms" in path_lower:
        return "terms"
    if "footer" in path_lower:
        return "footer"

    # First root component [0] and its descendants are typically the hero/banner
    if path.startswith("[0]") or path.startswith("0"):
        return "hero"

    # Second root component [1] is often a secondary hero or intro
    if path.startswith("[1]") or path.startswith("1"):
        return "intro_letter"

    return "other"


def _walk_with_sections(node: Any, path: str = "", depth: int = 0) -> List[dict]:
    """Walk tree and extract text with section detection.
    Only returns leaf text elements (textnode or nodes with direct content),
    avoiding duplicate aggregation from parent nodes."""
    results = []

    if isinstance(node, dict):
        tag = node.get("tagName", node.get("type", ""))
        attrs = node.get("attributes", {})
        comp_id = attrs.get("id", "")
        section = _detect_section(node, path, depth)

        # Check if this is a leaf text element
        is_leaf_text = False
        text = ""

        # Direct content (leaf text)
        direct = node.get("content", "")
        if isinstance(direct, str) and direct.strip():
            text = direct.strip()
            is_leaf_text = True

        # textnode type
        if tag == "textnode":
            if isinstance(direct, str) and direct.strip():
                text = direct.strip()
                is_leaf_text = True

        # If has children, recurse — don't aggregate child text here
        children = node.get("components", [])
        has_children = False
        if isinstance(children, list) and children:
            has_children = True
        elif isinstance(children, dict):
            has_children = True

        if has_children:
            # Only recurse, don't add parent's aggregated text
            if isinstance(children, list):
                for i, child in enumerate(children):
                    child_path = f"{path}/{tag}[{i}]" if path else f"{tag}[{i}]"
                    results.extend(_walk_with_sections(child, child_path, depth + 1))
            elif isinstance(children, dict):
                results.extend(_walk_with_sections(children, f"{path}/{tag}", depth + 1))
        elif is_leaf_text and text:
            # Leaf node with text
            results.append({
                "section": section,
                "tag": tag,
                "id": comp_id,
                "content": text,
            })

    elif isinstance(node, list):
        for i, item in enumerate(node):
            results.extend(_walk_with_sections(item, f"{path}[{i}]", depth))

    return results


def _find_and_replace_in_tree(
    node: Any,
    search_text: str,
    replacement: str,
    case_sensitive: bool = True,
) -> tuple[Any, int]:
    """
    Walk a GrapesJS component tree and replace matching text content.
    Handles both direct content fields and textnode children.
    Returns (modified_node, replacement_count).
    """
    if isinstance(node, list):
        new_list = []
        total_count = 0
        for item in node:
            modified, count = _find_and_replace_in_tree(
                item, search_text, replacement, case_sensitive
            )
            new_list.append(modified)
            total_count += count
        return new_list, total_count

    if not isinstance(node, dict):
        return node, 0

    result = dict(node)
    count = 0

    # Check direct content field
    if "content" in result and isinstance(result["content"], str):
        content = result["content"]
        search = search_text if case_sensitive else search_text.lower()
        target = content if case_sensitive else content.lower()

        if search in target:
            if case_sensitive:
                result["content"] = content.replace(search_text, replacement)
            else:
                idx = target.index(search)
                result["content"] = content[:idx] + replacement + content[idx + len(search_text):]
            count += 1

    # Recurse into children
    if "components" in result:
        children = result["components"]
        if isinstance(children, list):
            new_children = []
            for child in children:
                modified, child_count = _find_and_replace_in_tree(
                    child, search_text, replacement, case_sensitive
                )
                new_children.append(modified)
                count += child_count
            result["components"] = new_children
        elif isinstance(children, dict):
            modified, child_count = _find_and_replace_in_tree(
                children, search_text, replacement, case_sensitive
            )
            result["components"] = modified
            count += child_count

    return result, count


# =============================================================================
# GET QUOTING PROPOSAL CONTENT
# =============================================================================


class GetQuotingProposalContentInput(BaseModel):
    proposal_id: int = Field(description="ID of the quoting.Proposal")
    section: Optional[str] = Field(
        default=None,
        description="Optional: filter to a section (hero, intro_letter, opportunity, approach, pricing, terms, footer, other). "
        "If omitted, returns all text content grouped by section.",
    )


class GetQuotingProposalContentTool(BaseTool):
    """
    Extract text content from a quoting.Proposal in a compact, token-optimized format.
    Does NOT return full HTML/JSON — only the readable text elements grouped by section.
    """

    name: str = "get_quoting_proposal_content"
    description: str = (
        "Extract readable text content from a quoting.Proposal (GrapesJS json_design). "
        "Returns text elements grouped by section: hero, intro_letter, opportunity, "
        "approach, pricing, terms, footer, other. "
        "Token-optimized — does not return full HTML or JSON structure. "
        "Use this to understand what content exists before making changes."
    )
    args_schema: Type[BaseModel] = GetQuotingProposalContentInput

    def _run(self, proposal_id: int, section: Optional[str] = None) -> Dict[str, Any]:
        return self._get_sync(proposal_id, section)

    async def _arun(self, proposal_id: int, section: Optional[str] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(proposal_id, section)

    def _get_sync(self, proposal_id: int, section: Optional[str]) -> Dict[str, Any]:
        from quoting.models import Proposal

        try:
            proposal = Proposal.objects.select_related("quote", "quote__client").get(id=proposal_id)
        except Proposal.DoesNotExist:
            return {"error": f"Quoting proposal {proposal_id} not found"}

        acting = get_acting_user()
        if is_client(acting):
            client = proposal.quote.client
            if not client or client.id != acting.id:
                return {"error": "Proposal not found"}

        json_design = proposal.json_design or {}
        root_comps = _get_root_components(json_design)

        if not root_comps:
            return {
                "proposal_id": proposal_id,
                "title": proposal.quote.title or f"Proposal {proposal_id}",
                "status": proposal.status,
                "client": proposal.quote.client.name if proposal.quote.client else None,
                "message": "No content found in proposal json_design.",
                "sections": {},
            }

        all_elements = _walk_with_sections(root_comps)

        # Group by section
        sections: Dict[str, list] = {}
        for elem in all_elements:
            sec = elem.get("section", "other")
            if sec not in sections:
                sections[sec] = []
            sections[sec].append({
                "tag": elem["tag"],
                "id": elem["id"],
                "content": elem["content"][:300],
            })

        # Filter by requested section
        if section:
            matched = sections.get(section, [])
            if not matched:
                for key, items in sections.items():
                    if section.lower() in key.lower():
                        matched = items
                        break

            return {
                "proposal_id": proposal_id,
                "title": proposal.quote.title or f"Proposal {proposal_id}",
                "status": proposal.status,
                "client": proposal.quote.client.name if proposal.quote.client else None,
                "section_filter": section,
                "content": matched,
                "total_elements": len(matched),
                "available_sections": list(sections.keys()),
            }

        return {
            "proposal_id": proposal_id,
            "title": proposal.quote.title or f"Proposal {proposal_id}",
            "status": proposal.status,
            "client": proposal.quote.client.name if proposal.quote.client else None,
            "sections": sections,
            "total_elements": len(all_elements),
            "available_sections": list(sections.keys()),
        }


# =============================================================================
# UPDATE QUOTING PROPOSAL CONTENT
# =============================================================================


class UpdateQuotingProposalContentInput(BaseModel):
    proposal_id: int = Field(description="ID of the quoting.Proposal")
    search_text: str = Field(
        description="The exact text to find and replace in the proposal"
    )
    replacement_text: str = Field(description="The new text to replace with")
    case_sensitive: bool = Field(
        default=False,
        description="Whether the search should be case-sensitive (default: False)"
    )


class UpdateQuotingProposalContentTool(BaseTool):
    """
    Update text content in a quoting.Proposal.
    Finds the specified text in json_design (GrapesJS), replaces it, and saves.
    Token-optimized — only needs search_text and replacement_text.
    """

    name: str = "update_quoting_proposal_content"
    description: str = (
        "Update text in a quoting.Proposal's GrapesJS json_design. "
        "Finds the specified text and replaces it. "
        "Input: proposal_id, search_text, replacement_text. "
        "Case-insensitive by default. "
        "Use get_quoting_proposal_content first to see available text. "
        "Returns what was changed and how many replacements were made."
    )
    args_schema: Type[BaseModel] = UpdateQuotingProposalContentInput

    def _run(
        self,
        proposal_id: int,
        search_text: str,
        replacement_text: str,
        case_sensitive: bool = False,
    ) -> Dict[str, Any]:
        return self._update_sync(proposal_id, search_text, replacement_text, case_sensitive)

    async def _arun(
        self,
        proposal_id: int,
        search_text: str,
        replacement_text: str,
        case_sensitive: bool = False,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._update_sync)(
            proposal_id, search_text, replacement_text, case_sensitive
        )

    def _update_sync(
        self,
        proposal_id: int,
        search_text: str,
        replacement_text: str,
        case_sensitive: bool,
    ) -> Dict[str, Any]:
        from quoting.models import Proposal

        if (denied := client_must()):
            return {"success": False, "error": denied}

        if not search_text:
            return {"success": False, "error": "search_text cannot be empty. Use get_quoting_proposal_content to see available text."}

        try:
            proposal = Proposal.objects.select_related("quote").get(id=proposal_id)
        except Proposal.DoesNotExist:
            return {"error": f"Quoting proposal {proposal_id} not found"}

        json_design = proposal.json_design or {}
        root_comps = _get_root_components(json_design)

        if not root_comps:
            return {"error": "Proposal has no content in json_design."}

        # Find and replace in the tree
        modified_comps, count = _find_and_replace_in_tree(
            root_comps, search_text, replacement_text, case_sensitive
        )

        if count == 0:
            # Show available content to help user
            all_elements = _walk_with_sections(root_comps)
            suggestions = []
            for elem in all_elements[:15]:
                suggestions.append(f"[{elem['section']}/{elem['tag']}] {elem['content'][:80]}")

            return {
                "success": False,
                "error": f"Text '{search_text}' not found in proposal content.",
                "available_content": suggestions,
                "hint": "Use get_quoting_proposal_content to see all text elements.",
            }

        # Rebuild the json_design with modified components
        new_json = copy.deepcopy(json_design)
        try:
            pages = new_json.get("pages", [])
            if pages:
                frame = pages[0].get("frames", [])
                if frame:
                    frame[0]["component"]["components"] = modified_comps
        except (AttributeError, TypeError, IndexError):
            pass

        # Save
        proposal.json_design = new_json
        proposal.save(update_fields=["json_design", "updated_at"])

        return {
            "success": True,
            "proposal_id": proposal_id,
            "search_text": search_text,
            "replacement_text": replacement_text,
            "replacements_made": count,
            "message": f"Successfully replaced '{search_text}' with '{replacement_text}' ({count} occurrence(s)).",
        }
