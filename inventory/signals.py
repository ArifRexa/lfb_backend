from django.dispatch import receiver
from django.db.models.signals import post_migrate
from inventory.models import Location


@receiver(post_migrate)
def ensure_default_location(sender, app_config, **kwargs):
    if app_config.label != "inventory":
        return
    using = kwargs.get("using")
    Location.objects.using(using).get_or_create(name="Unassigned")
