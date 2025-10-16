import logging
import os
import meilisearch
from library.ai.types import FileData

collection_name = "library_assets"
client = None
MEILISEARCH_ENABLED = False

# Only initialize Meilisearch if URL and key are configured
MEILISEARCH_URL = os.getenv("MEILISEARCH_URL")
MEILISEARCH_KEY = os.getenv("MEILI_MASTER_KEY")

if MEILISEARCH_URL and MEILISEARCH_KEY:
    try:
        client = meilisearch.Client(MEILISEARCH_URL, MEILISEARCH_KEY)

        filterable_attributes = [
            "asset_type",
            "file_type",
            "project_id",
            "client_id",
        ]
        searchable_attributes = ["name", "description"]

        options = {
            "embedders": {
                "default": {
                    "source": "openAi",
                    "model": "text-embedding-3-small",
                    "apiKey": os.getenv("OPENAI_API_KEY"),
                }
            },
            "filterableAttributes": filterable_attributes,
        }

        embedder_name = "default"

        try:
            client.get_index(collection_name)
            MEILISEARCH_ENABLED = True
            logging.info(f"Meilisearch connected: Index {collection_name} found")
        except Exception as e:
            logging.info(f"Index {collection_name} not found. Creating it.")
            client.create_index(
                collection_name,
                options={"primaryKey": "id"},
            )
            client.index(collection_name).update_settings(options)
            MEILISEARCH_ENABLED = True
            logging.info(f"Meilisearch connected: Index {collection_name} created")
    except Exception as e:
        logging.warning(f"Failed to initialize Meilisearch: {e}")
        client = None
        MEILISEARCH_ENABLED = False
else:
    logging.info(
        "Meilisearch not configured (MEILISEARCH_URL or MEILI_MASTER_KEY missing). Running without search."
    )


def dict_to_filter(filter):
    result = []
    for key, value in filter.items():
        if key in filterable_attributes:
            if isinstance(value, list):
                result.append([f"{key} = {v}" for v in value])
            else:
                # Add quotes if the value is a string
                result.append(f'{key} = "{value}"')
    return result


def add_or_update_document(data: FileData):
    if not MEILISEARCH_ENABLED or not client:
        logging.debug("Meilisearch not enabled, skipping document add/update")
        return None
    return client.index(collection_name).add_documents([data.model_dump()])


def search_documents(
    query: str,
    limit: int = 10,
    offset: int = 0,
    enable_ai_search=False,
    filter={},
):
    """
    Docstring for search_documents
    :param query: user search query
    :param limit: number of docs to return
    :param offset: skip docs
    :param enable_ai_search: if enabled, uses AI search
    """
    if not MEILISEARCH_ENABLED or not client:
        logging.debug("Meilisearch not enabled, returning empty results")
        return {"hits": [], "estimatedTotalHits": 0}

    opt_params: dict = {
        "limit": int(limit or 20),
        "offset": int(offset or 0),
        "attributesToRetrieve": [
            "id",
            "name",
            "file",
            "file_type",
            "file_size",
            "asset_type",
        ],
        "filter": dict_to_filter(filter),
    }
    if enable_ai_search:
        opt_params.update({"hybrid": {"embedder": embedder_name}})
    response = client.index(collection_name).search(query, opt_params=opt_params)
    return response


def get_similar_documents(
    document_id: str | int,
    limit: int = 10,
    offset: int = 0,
    filter={},
):
    if not MEILISEARCH_ENABLED or not client:
        logging.debug("Meilisearch not enabled, returning empty results")
        return {"hits": [], "estimatedTotalHits": 0}

    params: dict = {
        "limit": int(limit or 20),
        "offset": int(offset or 0),
        "attributesToRetrieve": [
            "id",
            "name",
            "file",
            "file_type",
            "file_size",
            "asset_type",
        ],
        "filter": dict_to_filter(filter),
    }

    response = client.index(collection_name).get_similar_documents(
        {"id": document_id, "embedder": embedder_name} | params
    )
    return response
