import logging
from pydantic import BaseModel
from django.db.models import Q
from pgvector.django import CosineDistance
from langchain_core.messages import SystemMessage, HumanMessage

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from .embeddings import EmbeddingService
from .relationship_graph import expand_with_neighbors

logger = logging.getLogger(__name__)

_embedding_svc = EmbeddingService()


class SubQueryDecomposition(BaseModel):
    sub_queries: list[str]


_DECOMPOSE_SYSTEM = """
Break this business analytics question into 2-4 targeted database search queries.
Each sub-query should focus on a different aspect: the metric, the entity, the time dimension.
Use technical/database language rather than business language.

Examples:
- "what's our margin on HB?" →
  ["invoice total revenue billing amount", "unit cost line item calculation markup", "client user name lookup"]
- "Carter's output this month" →
  ["task completed assignee staff", "user person name lookup", "project work completed count"]

Return ONLY the sub_queries list. 3-4 entries is ideal.
"""


def decompose_question(question: str) -> list[str]:
    """
    Use Haiku to decompose a business question into targeted schema search sub-queries.
    Falls back to the original question if the call fails.
    """
    try:
        # max_tokens=300: list of 3-4 short strings + Anthropic tool-call wrapper overhead
        structured = get_llm(fast=True, max_tokens=300).with_structured_output(SubQueryDecomposition)
        result = invoke_with_trace(
            structured,
            [
                SystemMessage(content=_DECOMPOSE_SYSTEM),
                HumanMessage(content=question),
            ],
            operation_name="nl_decompose_question",
            agent_name="nl_reporting",
            phase="llm",
            fast=True,
        )
        return result.sub_queries[:4]
    except Exception as exc:
        logger.warning("Question decomposition failed: %s", exc)
        return [question]


def _vector_search(query: str, top_k: int = 5) -> list[str]:
    """pgvector cosine similarity search — semantic matching."""
    try:
        from .models import SchemaEmbedding
        embedding = _embedding_svc.embed(query)
        results = (
            SchemaEmbedding.objects
            .annotate(distance=CosineDistance("embedding", embedding))
            .order_by("distance")[:top_k]
        )
        return [r.table_name for r in results]
    except Exception as exc:
        logger.warning("Vector search failed for query '%s': %s", query[:50], exc)
        return []


def _keyword_search(query: str, top_k: int = 4) -> list[str]:
    """
    PostgreSQL full-text keyword search on schema document content.
    Handles cases where the query directly mentions column or table names.
    """
    try:
        from .models import SchemaEmbedding
        results = (
            SchemaEmbedding.objects
            .filter(
                Q(content__icontains=query)
                | Q(table_name__icontains=query)
            )
            [:top_k]
        )
        return [r.table_name for r in results]
    except Exception as exc:
        logger.warning("Keyword search failed for query '%s': %s", query[:50], exc)
        return []


def retrieve_schema_for_question(
    question: str,
    sub_queries: list[str] | None = None,
    extra_tables: list[str] | None = None,
) -> dict:
    """
    Full agentic retrieval pipeline:
    1. Decompose question into targeted sub-queries (if not provided)
    2. Run vector + keyword search for each sub-query and the original question
    3. Union all retrieved tables
    4. Expand with FK neighbors (depth=1) via relationship graph
    5. Fetch and return schema documents for all relevant tables

    Returns:
        schema_context: str  — concatenated table docs ready for LLM prompt
        retrieved_tables: list[str]  — tables from search (pre-expansion)
        expanded_tables: list[str]  — all tables including FK neighbors
        sub_queries: list[str]  — the sub-queries that were used
    """
    if sub_queries is None:
        sub_queries = decompose_question(question)

    # Collect tables from all search passes
    core_tables: set[str] = set(extra_tables or [])

    for sq in sub_queries:
        core_tables.update(_vector_search(sq, top_k=4))
        core_tables.update(_keyword_search(sq, top_k=3))

    # Also search on the raw question to catch direct matches
    core_tables.update(_vector_search(question, top_k=3))

    # FK graph expansion — add direct neighbors so JOINs have full context
    all_tables = expand_with_neighbors(list(core_tables), depth=1)

    # Fetch schema docs — ordered: core tables first, then FK neighbors
    from .models import SchemaEmbedding
    docs = SchemaEmbedding.objects.filter(table_name__in=all_tables)
    doc_map = {d.table_name: d.content for d in docs}

    ordered = list(core_tables) + [t for t in all_tables if t not in core_tables]
    context_parts = [doc_map[t] for t in ordered if t in doc_map]

    return {
        "schema_context": "\n\n---\n\n".join(context_parts),
        "retrieved_tables": list(core_tables),
        "expanded_tables": list(all_tables),
        "sub_queries": sub_queries,
    }


def retrieve_targeted_schema(table_names: list[str]) -> str:
    """Fetch schema docs for specific tables by name (used in gap-fill retrieval)."""
    from .models import SchemaEmbedding
    docs = SchemaEmbedding.objects.filter(table_name__in=table_names)
    return "\n\n---\n\n".join(d.content for d in docs)
