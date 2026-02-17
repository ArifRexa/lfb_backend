"""
Meilisearch index for email messages.
Follows the same pattern as library/ai/meilisearch/__init__.py.
"""
import logging
import os
import meilisearch
from integration.search.types import EmailDocument

collection_name = "email_messages"

filterable_attributes = [
    "thread_id",
    "client_id",
    "project_id",
    "sender_email",
    "has_attachments",
    "is_processed_by_ai",
]

searchable_attributes = [
    "subject",
    "body_text",
    "sender_name",
    "sender_email",
    "attachment_names",
]

options = {
    "embedders": {
        "default": {
            "source": "openAi",
            "model": "text-embedding-3-small",
            "apiKey": os.getenv("OPENAI_API_KEY"),
        }
    },
    "filterableAttributes": filterable_attributes,
    "searchableAttributes": searchable_attributes,
}

embedder_name = "default"

try:
    client = meilisearch.Client(
        os.getenv("MEILISEARCH_URL", "http://localhost:7700"),
        api_key=os.getenv("MEILI_MASTER_KEY"),
    )
except Exception as e:
    logging.error(f"Failed to initialize Meilisearch client for email_messages: {e}")
    client = None

if client:
    try:
        client.get_index(collection_name)
    except Exception:
        logging.info(f"Index {collection_name} not found. Creating it.")
        client.create_index(
            collection_name,
            options={"primaryKey": "id"},
        )
        client.index(collection_name).update_settings(options)


def dict_to_filter(filter_dict):
    """Convert a dict of filters to Meilisearch filter format."""
    result = []
    for key, value in filter_dict.items():
        if key in filterable_attributes:
            if isinstance(value, list):
                result.append([f"{key} = {v}" for v in value])
            elif isinstance(value, str):
                result.append(f'{key} = "{value}"')
            elif isinstance(value, bool):
                result.append(f'{key} = {str(value).lower()}')
            else:
                result.append(f'{key} = {value}')
    return result


def add_or_update_email_document(data: EmailDocument):
    """Index or update an email document in Meilisearch."""
    if client is None:
        logging.warning("Meilisearch client not available. Skipping email indexing.")
        return None
    return client.index(collection_name).add_documents([data.model_dump()])


def search_emails(
    query: str,
    limit: int = 10,
    offset: int = 0,
    enable_ai_search: bool = False,
    filter: dict = None,
):
    """
    Search email messages with full-text or hybrid search.

    Args:
        query: Search query string
        limit: Max results to return
        offset: Skip results
        enable_ai_search: Enable hybrid (semantic) search
        filter: Dict of filter criteria

    Returns:
        Meilisearch search response
    """
    if client is None:
        logging.warning("Meilisearch client not available.")
        return {"hits": [], "estimatedTotalHits": 0}

    opt_params = {
        "limit": int(limit or 10),
        "offset": int(offset or 0),
        "attributesToRetrieve": [
            "id",
            "message_id",
            "thread_id",
            "subject",
            "body_text",
            "sender_email",
            "sender_name",
            "client_id",
            "client_name",
            "project_id",
            "project_name",
            "received_at",
            "has_attachments",
            "attachments_count",
            "attachment_names",
            "attachment_asset_ids",
        ],
        "filter": dict_to_filter(filter or {}),
        "attributesToCrop": ["body_text"],
        "cropLength": 200,
    }

    if enable_ai_search:
        opt_params["hybrid"] = {"embedder": embedder_name}

    return client.index(collection_name).search(query, opt_params=opt_params)


def delete_email_document(document_id: int):
    """Delete an email document from Meilisearch."""
    if client is None:
        return None
    return client.index(collection_name).delete_document(document_id)
