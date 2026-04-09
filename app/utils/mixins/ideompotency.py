import json
import hashlib

from django.core.cache import cache

from rest_framework.response import Response
from rest_framework.exceptions import ValidationError

from app.utils.exceptions import ConflictException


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
    CACHE_TTL = 60 * 60 * 24 # 24 hours
    LOCK_TTL = 60 # 1 minute
    IDEMPOTENT_METHODS = ["POST"] # Only POST by default, can be extended to PUT/PATCH if needed


    def get_idempotency_key(self, request):
        return (
            request.META.get(self.idempotency_header)
            or request.headers.get("Idempotency-Key")
        )

    def get_namespace(self):
        try:
            serializer = self.get_serializer_class()
            model = serializer.Meta.model
            return f"{model._meta.app_label}.{model._meta.model_name}"
        except Exception:
            return f"view.{self.__class__.__name__.lower()}"

    def get_cache_key(self, key):
        return f"idempotency:{self.get_namespace()}:{key}"

    def get_lock_key(self, key):
        return f"{self.get_cache_key(key)}:lock"

    def get_request_hash(self, data):
        return hashlib.sha256(
            json.dumps(data, sort_keys=True, default=str).encode()
        ).hexdigest()

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)

        if request.method not in self.IDEMPOTENT_METHODS:
            return

        idem_key = self.get_idempotency_key(request)

        if not idem_key:
            raise ValidationError({"detail": "Idempotency-Key header is required"})

        self._cache_key = self.get_cache_key(idem_key)
        self._lock_key = self.get_lock_key(idem_key)
        self._request_hash = self.get_request_hash(request.data)

        cached = cache.get(self._cache_key)

        if cached:
            if cached["request_hash"] != self._request_hash:
                raise ValidationError({
                    "detail": "Request body mismatch for this idempotency key"
                })

            # store payload only
            self._cached_payload = cached
            self._skip_view = True
            return

        self._skip_view = False

        if not cache.add(self._lock_key, "locked", timeout=self.LOCK_TTL):
            raise ConflictException()

    # DISPATCH (skip view execution)
    def dispatch(self, request, *args, **kwargs):
        self._cached_payload = None
        self._skip_view = False

        response = super().dispatch(request, *args, **kwargs)

        return response

    # FINALIZE (store response if not cached)
    def finalize_response(self, request, response, *args, **kwargs):

        # If cached override BEFORE DRF finalizes
        if hasattr(self, "_cached_payload") and self._cached_payload:
            response = Response(
                self._cached_payload["data"],
                status=self._cached_payload["status"],
            )

        response = super().finalize_response(request, response, *args, **kwargs)

        # Store response (only if not cached)
        if (
            request.method in self.IDEMPOTENT_METHODS
            and hasattr(self, "_cache_key")
            and not getattr(self, "_cached_payload", None)
        ):
            try:
                cache.set(
                    self._cache_key,
                    {
                        "request_hash": self._request_hash,
                        "data": getattr(response, "data", None),
                        "status": response.status_code,
                    },
                    timeout=self.CACHE_TTL,
                )
            finally:
                # Always release lock
                cache.delete(self._lock_key)

        return response
