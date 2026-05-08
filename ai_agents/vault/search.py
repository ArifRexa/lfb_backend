"""
Meilisearch adapter for the Bravo vault.

Builds and queries the `bravo_vault` index. Deliberately lexical (no embedder) —
the vault is a factual SOP/reference corpus where BM25-style ranking outperforms
semantic search and costs nothing.
"""
import hashlib
import logging
import os
from typing import Any, Optional

import meilisearch
from django.conf import settings

from ai_agents.vault.loader import VaultLoader, VaultNote

logger = logging.getLogger(__name__)


INDEX_SETTINGS = {
    # Order matters: earlier attributes get higher ranking weight.
    "searchableAttributes": ["title", "headings", "tags", "body"],
    "filterableAttributes": ["tags", "path"],
    "rankingRules": [
        "words",
        "typo",
        "proximity",
        "attribute",
        "sort",
        "exactness",
    ],
}


def _index_name() -> str:
    return getattr(settings, "VAULT_MEILI_INDEX", "bravo_vault")


def _get_client() -> Optional[meilisearch.Client]:
    try:
        return meilisearch.Client(
            os.getenv("MEILISEARCH_URL", "http://localhost:7700"),
            api_key=os.getenv("MEILI_MASTER_KEY"),
        )
    except Exception as exc:
        logger.error("Meilisearch client init failed: %s", exc)
        return None


def _note_id(path: str) -> str:
    # Meilisearch primary keys must be [A-Za-z0-9_-]; path contains slashes + dots.
    return hashlib.sha1(path.encode("utf-8")).hexdigest()[:16]


def _note_to_doc(note: VaultNote) -> dict[str, Any]:
    return {
        "id": _note_id(note.path),
        "path": note.path,
        "title": note.title,
        "headings": note.headings,
        "body": note.body,
        "tags": note.tags,
    }


def reindex(notes: Optional[list[VaultNote]] = None) -> dict[str, Any]:
    """Drop and rebuild the vault index. Returns telemetry dict."""
    client = _get_client()
    if client is None:
        return {"status": "error", "error": "meili_client_unavailable"}

    if notes is None:
        notes = VaultLoader.instance().scan()

    index_name = _index_name()

    try:
        client.delete_index(index_name)
    except Exception:
        # Fine if it never existed.
        pass

    try:
        client.create_index(index_name, {"primaryKey": "id"})
    except Exception as exc:
        logger.error("Failed to create vault index %s: %s", index_name, exc)
        return {"status": "error", "error": str(exc)}

    index = client.index(index_name)
    index.update_settings(INDEX_SETTINGS)

    docs = [_note_to_doc(n) for n in notes]
    if docs:
        index.add_documents(docs)

    logger.info("Reindexed %d vault notes into %s", len(docs), index_name)
    return {"status": "ok", "indexed": len(docs), "index": index_name}


def search(query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Search the vault index. Returns list of {path, title, snippet, tags}."""
    client = _get_client()
    if client is None:
        return []

    try:
        response = client.index(_index_name()).search(
            query,
            {
                "limit": int(limit or 5),
                "attributesToRetrieve": ["path", "title", "tags"],
                "attributesToCrop": ["body"],
                "cropLength": 40,
                "attributesToHighlight": ["body"],
                "highlightPreTag": "**",
                "highlightPostTag": "**",
            },
        )
    except Exception as exc:
        logger.warning("Vault search failed for %r: %s", query, exc)
        return []

    hits: list[dict[str, Any]] = []
    for h in response.get("hits", []):
        formatted = h.get("_formatted", {}) or {}
        snippet = formatted.get("body") or ""
        hits.append(
            {
                "path": h.get("path"),
                "title": h.get("title"),
                "snippet": snippet,
                "tags": h.get("tags") or [],
            }
        )
    return hits
