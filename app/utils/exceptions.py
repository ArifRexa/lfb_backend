from drf_standardized_errors.formatter import ExceptionFormatter as ExceptionFormatter_
from drf_standardized_errors.types import ErrorResponse
from django.db.models import ProtectedError
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from drf_standardized_errors.handler import exception_handler
from drf_standardized_errors.types import Error


def custom_exception_handler(exc, context):
    if isinstance(exc, ProtectedError):
        error_response = ErrorResponse(
            type="validation_error",
            errors=[
                Error(
                    code="protected_delete",
                    detail="Cannot delete this order because it has related order items.",
                    attr=None,
                )
            ],
        )

        error = error_response.errors[0]
        return Response(
            {
                "success": False,
                "type": error_response.type,
                "code": error.code,
                "error": error.detail,
                "field": error.attr,
                "index": None,
                "error_list": [
                    {"code": e.code, "detail": e.detail, "field": e.attr}
                    for e in error_response.errors
                ],
            },
            status=status.HTTP_409_CONFLICT,
        )

    return exception_handler(exc, context)


class ExceptionFormatter(ExceptionFormatter_):
    def format_error_response(self, error_response: ErrorResponse):
        error = error_response.errors[0]
        return {
            "success": False,
            "type": error_response.type,
            "code": error.code,
            "error": error.detail,
            "field": error.attr,
            "index": None,
            "error_list": [
                {"code": e.code, "detail": e.detail, "field": e.attr}
                for e in error_response.errors
            ],
        }


class ScrappingException(Exception):
    def __init__(self, message="", data={}, *args: object) -> None:
        super().__init__(message, *args)
        self.data = data


class ConflictException(APIException):
    status_code = 409
    default_detail = "Request already in progress"
    default_code = "conflict"
