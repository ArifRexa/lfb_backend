import json
import hashlib

from django.core.cache import cache
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError

from app.utils.exceptions import ConflictException


def idempotent(func):
    func._idempotent_enabled = True
    return func


class IdempotencyMixin:
    """
    Reusable Idempotency Mixin for DRF views

    Features:
    - idempotent_actions = ["create", ...]
    - @idempotent decorator
    - Prevent duplicate requests
    - Cache success + error responses
    - Request body validation via hashing
    - Locking to prevent race conditions
    """

    idempotency_header = "HTTP_X_IDEMPOTENCY_KEY"
    CACHE_TTL = 60 * 60 * 24
    LOCK_TTL = 60

    UNSAFE_METHODS = ["POST", "PUT", "PATCH", "DELETE"]

    def get_idempotency_key(self, request):
        return request.META.get(self.idempotency_header) or request.headers.get(
            "Idempotency-Key"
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

    def is_idempotent_enabled(self, request):
        action_name = getattr(self, "action", None)

        if action_name:
            action = getattr(self, action_name, None)
            if getattr(action, "_idempotent_enabled", False):
                return True

        actions = getattr(self, "idempotent_actions", None)

        if actions is not None:
            if len(actions) == 0:
                return request.method in self.UNSAFE_METHODS
            return action_name in actions

        return False

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)

        if not self.is_idempotent_enabled(request):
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
                raise ValidationError(
                    {"detail": "Request body mismatch for this idempotency key"}
                )

            self._cached_payload = cached
            return

        if not cache.add(self._lock_key, "locked", timeout=self.LOCK_TTL):
            raise ConflictException("Request already in progress")

    def dispatch(self, request, *args, **kwargs):
        self._cached_payload = None
        return super().dispatch(request, *args, **kwargs)

    def finalize_response(self, request, response, *args, **kwargs):

        if getattr(self, "_cached_payload", None):
            response = Response(
                self._cached_payload["data"],
                status=self._cached_payload["status"],
            )

        response = super().finalize_response(request, response, *args, **kwargs)

        if (
            self.is_idempotent_enabled(request)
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
                cache.delete(self._lock_key)

        return response
