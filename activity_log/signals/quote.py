from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from activity_log.constants import ActivityType
from activity_log.services import ActivityService
from quoting.models import Quote, QuoteStatusChoices


@receiver(pre_save, sender=Quote)
def quote_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._activity_old_status = None
        return

    try:
        old = Quote.objects.only("status").get(pk=instance.pk)
        instance._activity_old_status = old.status
    except Quote.DoesNotExist:
        instance._activity_old_status = None


@receiver(post_save, sender=Quote)
def quote_post_save(sender, instance, created, **kwargs):
    if created:
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.QUOTE_CREATED,
            message=f"Quote {instance.code} created",
        )
        return

    old_status = getattr(instance, "_activity_old_status", None)
    if (
        old_status != QuoteStatusChoices.APPROVED
        and instance.status == QuoteStatusChoices.APPROVED
    ):
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.QUOTE_APPROVED,
            message=f"Quote {instance.code} approved",
        )
