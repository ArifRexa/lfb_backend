from django.core.cache import cache
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from purchase_order.models.vendor import Vendor

VENDOR_LIST_CACHE_KEYS = "vendors:list:keys"


@receiver(post_save, sender=Vendor)
@receiver(post_delete, sender=Vendor)
def invalidate_vendor_list_cache(sender, instance, **kwargs):
    cached_keys = cache.get(VENDOR_LIST_CACHE_KEYS, [])
    for cache_key in cached_keys:
        cache.delete(cache_key)
    cache.delete(VENDOR_LIST_CACHE_KEYS)