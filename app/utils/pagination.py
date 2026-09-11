from collections import OrderedDict

from rest_framework import response
from rest_framework.pagination import (
    CursorPagination,
    LimitOffsetPagination,
    PageNumberPagination,
)


class StandardPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 100


class DummyPagination(PageNumberPagination):
    def paginate_queryset(self, queryset, request, view=None):
        return queryset

    def get_paginated_response(self, data):
        return response.Response(
            OrderedDict(
                [
                    ("count", len(data)),
                    ("next", None),
                    ("previous", None),
                    ("results", data),
                ]
            )
        )


class StandardLimitOffsetPagination(LimitOffsetPagination):
    default_limit = 20


class StandardCursorPagination(CursorPagination):
    page_size = 20
    ordering = "name"


class InvoiceDueDateCursorPagination(CursorPagination):
    page_size = 20
    ordering = ("due_date", "id")


class ProductVariantCursorPagination(CursorPagination):
    page_size = 20
    ordering = ("size_rank", "color", "name", "id")

    def get_ordering(self, request, queryset, view):
        return ("size_rank", "color", "name", "id")
