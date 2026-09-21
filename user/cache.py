from functools import wraps

from django.core.cache import cache
from django.utils.cache import add_never_cache_headers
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
    """Cache by version on the server while preventing downstream caching."""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        version = get_clients_list_cache_version()
        cached_view = cache_page(
            CLIENTS_LIST_CACHE_TTL,
            key_prefix=f"clients-v{version}",
        )(view_func)
        response = cached_view(request, *args, **kwargs)
        # DRF responses are cached after rendering. Apply browser headers after
        # that callback so "private" doesn't prevent the server-side cache write.
        if hasattr(response, "add_post_render_callback"):
            response.add_post_render_callback(add_never_cache_headers)
        else:
            add_never_cache_headers(response)
        return response

    return _wrapped
