from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from client.models import ClientProfile
from user.cache import invalidate_clients_list_cache
from user.models import User


@receiver(post_save, sender=User)
@receiver(post_delete, sender=User)
@receiver(post_save, sender=ClientProfile)
@receiver(post_delete, sender=ClientProfile)
def invalidate_clients_list_on_change(sender, **kwargs):
    invalidate_clients_list_cache()
