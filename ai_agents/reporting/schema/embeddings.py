import hashlib
from openai import OpenAI
from django.conf import settings

EMBEDDING_MODEL = "text-embedding-3-small"  # 1536 dims, cheap, fast


def _get_client() -> OpenAI:
    """Return OpenAI client using key from Django settings."""
    api_key = getattr(settings, "OPENAI_API_KEY", None)
    if not api_key:
        raise ValueError(
            "OPENAI_API_KEY is required for schema embeddings (RAG retrieval) "
            "regardless of LLM_PROVIDER — Anthropic has no embedding API."
        )
    return OpenAI(api_key=api_key)


class EmbeddingService:

    def hash(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def embed(self, text: str) -> list[float]:
        response = _get_client().embeddings.create(model=EMBEDDING_MODEL, input=text)
        return response.data[0].embedding

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        response = _get_client().embeddings.create(model=EMBEDDING_MODEL, input=texts)
        return [item.embedding for item in response.data]
