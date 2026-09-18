from functools import wraps

from django.core.cache import cache
from django.views.decorators.cache import cache_page

CLIENTS_LIST_CACHE_VERSION_KEY = "user:clients:list:version"
CLIENTS_LIST_CACHE_TTL = 60 * 5


def get_clients_list_cache_version() -> int:
    return cache.get(CLIENTS_LIST_CACHE_VERSION_KEY) or 0


def invalidate_clients_list_cache() -> None:
    """Bump the clients-list cache version so cache_page keys miss immediately."""
    try:
        cache.incr(CLIENTS_LIST_CACHE_VERSION_KEY)
        return
    except ValueError:
        pass
    except Exception:
        return

    try:
        if cache.add(CLIENTS_LIST_CACHE_VERSION_KEY, 1, timeout=None):
            return
        cache.incr(CLIENTS_LIST_CACHE_VERSION_KEY)
    except Exception:
        pass


def cache_clients_list(view_func):
    """cache_page wrapper that reads the version key on each request."""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        version = get_clients_list_cache_version()
        cached_view = cache_page(
            CLIENTS_LIST_CACHE_TTL,
            key_prefix=f"clients-v{version}",
        )(view_func)
        return cached_view(request, *args, **kwargs)

    return _wrapped
