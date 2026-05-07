from django.db import models
from pgvector.django import VectorField


class SchemaEmbedding(models.Model):
    """Semantic embedding for one reporting DB table — used for RAG-based schema retrieval."""

    table_name = models.CharField(max_length=100, unique=True, db_index=True)
    app_label = models.CharField(max_length=50)
    model_name = models.CharField(max_length=100)
    # Full semantic document: table purpose + columns + FK relationships + example SQL
    content = models.TextField()
    # SHA-256 of content — used for incremental sync (skip if unchanged)
    content_hash = models.CharField(max_length=64)
    # text-embedding-3-small: 1536 dimensions
    embedding = VectorField(dimensions=1536)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "ai_agents"
        db_table = "bravo_schema_embedding"

    def __str__(self):
        return self.table_name
