import json
import hashlib

from django.core.cache import cache
from django.db import transaction

from rest_framework import status
from rest_framework.response import Response
from rest_framework.exceptions import APIException


class IdempotencyMixin:
    """
    Reusable Idempotency Mixin for DRF views

    Features:
    - Prevent duplicate requests
    - Cache success + error responses
    - Request body validation via hashing
    - Locking to prevent race conditions
    """

    idempotency_header = "HTTP_X_IDEMPOTENCY_KEY"
    CACHE_TTL = 60 * 60 * 24  # 24 hours
    LOCK_TTL = 60  # seconds
    IDEMPOTENCY_NAMESPACE = "default"

    def get_idempotency_key(self, request):
        return (
            request.META.get(self.idempotency_header)
            or request.headers.get("Idempotency-Key")
        )

    def get_namespace(self):
        """
        Override this per view (e.g. 'invoice', 'payment')
        """
        return self.IDEMPOTENCY_NAMESPACE

    def get_cache_key(self, key):
        return f"idempotency:{self.get_namespace()}:{key}"

    def get_lock_key(self, key):
        return f"{self.get_cache_key(key)}:lock"

    def get_request_hash(self, data):
        return hashlib.sha256(
            json.dumps(data, sort_keys=True, default=str).encode()
        ).hexdigest()

    def handle_idempotent_request(self, request, handler_func):
        """
        handler_func, function that contains your business logic
        """

        idem_key = self.get_idempotency_key(request)

        if not idem_key:
            return Response(
                {"detail": "Idempotency-Key header is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cache_key = self.get_cache_key(idem_key)
        lock_key = self.get_lock_key(idem_key)

        request_hash = self.get_request_hash(request.data)

        # Check cache for existing response
        cached = cache.get(cache_key)
        if cached:
            if cached["request_hash"] != request_hash:
                return Response(
                    {
                        "detail": "Request body does not match previous request for this idempotency key"
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            return Response(
                cached["data"],
                status=cached["status"],
            )

       # Acquire lock
        if not cache.add(lock_key, "locked", timeout=self.LOCK_TTL):
            return Response(
                {"detail": "Request already in progress"},
                status=status.HTTP_409_CONFLICT,
            )

        try:
            response_obj = handler_func()

            # Normalize DRF Response
            if isinstance(response_obj, Response):
                data = response_obj.data
                status_code = response_obj.status_code
            else:
                data = response_obj
                status_code = status.HTTP_200_OK

            # Cache the response
            cache.set(
                cache_key,
                {
                    "request_hash": request_hash,
                    "data": data,
                    "status": status_code,
                },
                timeout=self.CACHE_TTL,
            )

            return Response(data, status=status_code)

        except APIException as e:
            cache.set(
                cache_key,
                {
                    "request_hash": request_hash,
                    "data": e.detail,
                    "status": e.status_code,
                },
                timeout=self.CACHE_TTL,
            )
            raise

        except Exception as e:
            error_data = {"detail": str(e)}

            cache.set(
                cache_key,
                {
                    "request_hash": request_hash,
                    "data": error_data,
                    "status": status.HTTP_500_INTERNAL_SERVER_ERROR,
                },
                timeout=self.CACHE_TTL,
            )
            raise

        finally:
            # Release lock
            cache.delete(lock_key)