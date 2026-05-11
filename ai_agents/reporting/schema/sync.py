import logging
from .introspector import DjangoSchemaIntrospector
from .normalizer import SchemaDocumentNormalizer
from .embeddings import EmbeddingService

logger = logging.getLogger(__name__)


class SchemaEmbeddingSyncService:
    """
    Syncs schema embeddings for all REPORTING_TABLES.

    Incremental: compares SHA-256 hash of each table's semantic document
    against the stored hash. Only re-embeds tables whose document changed.
    This means you pay for OpenAI embedding calls only when models change.

    Also calls Haiku to auto-generate descriptions for tables that lack
    a meaningful class docstring — result is stored in content and reused.
    """

    def sync(self, force: bool = False) -> dict:
        from .models import SchemaEmbedding

        introspector = DjangoSchemaIntrospector()
        normalizer = SchemaDocumentNormalizer()
        embedding_svc = EmbeddingService()

        schema = introspector.extract()
        documents = normalizer.normalize(schema)

        created = updated = skipped = 0

        for doc in documents:
            new_hash = embedding_svc.hash(doc["content"])
            existing = SchemaEmbedding.objects.filter(table_name=doc["id"]).first()

            if not force and existing and existing.content_hash == new_hash:
                skipped += 1
                continue

            embedding = embedding_svc.embed(doc["content"])

            if existing:
                existing.content = doc["content"]
                existing.content_hash = new_hash
                existing.embedding = embedding
                existing.app_label = doc["metadata"]["app"]
                existing.model_name = doc["metadata"]["model"]
                existing.save()
                updated += 1
                logger.info("Updated schema embedding: %s", doc["id"])
            else:
                SchemaEmbedding.objects.create(
                    table_name=doc["id"],
                    app_label=doc["metadata"]["app"],
                    model_name=doc["metadata"]["model"],
                    content=doc["content"],
                    content_hash=new_hash,
                    embedding=embedding,
                )
                created += 1
                logger.info("Created schema embedding: %s", doc["id"])

        logger.info(
            "Schema sync complete: %d created, %d updated, %d skipped",
            created, updated, skipped,
        )
        return {"created": created, "updated": updated, "skipped": skipped}
