import os
import meilisearch
from django.conf import settings

from library.ai.types import FileData


collection_name = "assets"
client = meilisearch.Client("http://127.0.0.1:7700")

try:
    client.get_index(collection_name)
except Exception:
    client.create_index(collection_name)

filterable_attributes = [
    "asset_type",
    "file_type",
    "project_id",
    "client_id",
]  # attributes that can be used to filter search results
searchable_attributes = ["name", "description"]  # attributes that can be searched on

options = {
    "embedders": {
        "default": {
            "source": "openAi",
            "model": "text-embedding-3-small",
            "apiKey": os.getenv("OPENAI_API_KEY"),
        },
        # "assets-ollama": {
        #     "source": "ollama",
        #     "model": "mxbai-embed-large:latest",
        #     "dimension": "1024",
        # },
    },
    "filterableAttributes": filterable_attributes,
}

embedder_name = "assets-openai"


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
        "limit": limit or 20,
        "offset": offset or 0,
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
