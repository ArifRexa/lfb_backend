import logging
import os
import meilisearch
from library.ai.types import FileData

collection_name = "library_assets"

filterable_attributes = [
    "asset_type",
    "file_type",
    "project_id",
    "client_id",
    "created_by_id",
    "content_type_name",
    "content_type_id",
]  # attributes that can be used to filter search results
searchable_attributes = ["name", "description", "tags"]  # attributes that can be searched on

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
    logging.error(f"Failed to initialize Meilisearch client: {e}")
    client = None


if client:
    try:
        client.get_index(collection_name)
    except meilisearch.errors.MeilisearchError:
        logging.info(f"Index {collection_name} not found. Creating it.")
        try:
            client.create_index(
                collection_name,
                options={"primaryKey": "id"},
            )
            client.index(collection_name).update_settings(options)
        except meilisearch.errors.MeilisearchError:
            logging.error(
                "Failed to create Meilisearch index %s. "
                "Search will be unavailable.", collection_name
            )
            client = None


def dict_to_filter(filter):
    result = []
    for key, value in filter.items():
        if key in filterable_attributes:
            if isinstance(value, list):
                result.append([f"{key} = {v}" for v in value])
            else:
                # Add quotes only if the value is a string
                if isinstance(value, str):
                    result.append(f'{key} = "{value}"')
                else:
                    # For integers, booleans, etc., no quotes
                    result.append(f'{key} = {value}')
    return result


def add_or_update_document(data: FileData):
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
            "tags"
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
            "tags",
        ],
        "filter": dict_to_filter(filter),
    }

    response = client.index(collection_name).get_similar_documents(
        {"id": document_id, "embedder": embedder_name} | params
    )
    return response
