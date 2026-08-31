import hashlib

from django.conf import settings

from ai_agents.observability.openai_client import get_openai_client
from ai_agents.observability.traceable import trace_llm_operation

EMBEDDING_MODEL = "text-embedding-3-small"  # 1536 dims, cheap, fast


def _get_client():
    """Return OpenAI client using key from Django settings."""
    api_key = getattr(settings, "OPENAI_API_KEY", None)
    if not api_key:
        raise ValueError(
            "OPENAI_API_KEY is required for schema embeddings (RAG retrieval) "
            "regardless of LLM_PROVIDER — Anthropic has no embedding API."
        )
    return get_openai_client()


class EmbeddingService:

    def hash(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @trace_llm_operation("schema_embed", "schema_embeddings", default_provider="openai", default_model=EMBEDDING_MODEL)
    def embed(self, text: str) -> list[float]:
        response = _get_client().embeddings.create(model=EMBEDDING_MODEL, input=text)
        return response.data[0].embedding

    @trace_llm_operation("schema_embed_batch", "schema_embeddings", default_provider="openai", default_model=EMBEDDING_MODEL)
    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        response = _get_client().embeddings.create(model=EMBEDDING_MODEL, input=texts)
        return [item.embedding for item in response.data]
