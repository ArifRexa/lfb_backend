from django.core.cache import cache
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import User, ClientUser
from client.models import ClientProfile

CLIENTS_CACHE_KEY = "users:get_clients"


@receiver(post_save, sender=User)
@receiver(post_delete, sender=User)
@receiver(post_save, sender=ClientUser)
@receiver(post_delete, sender=ClientUser)
@receiver(post_save, sender=ClientProfile)
@receiver(post_delete, sender=ClientProfile)
def invalidate_clients_cache(sender, instance, **kwargs):
    cache.delete(CLIENTS_CACHE_KEY)