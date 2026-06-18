from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from activity_log.constants import ActivityType
from activity_log.services import ActivityService
from client.models import Order


@receiver(pre_save, sender=Order)
def order_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._activity_old_status = None
        return

    try:
        old = Order.objects.only("status").get(pk=instance.pk)
        instance._activity_old_status = old.status
    except Order.DoesNotExist:
        instance._activity_old_status = None


@receiver(post_save, sender=Order)
def order_post_save(sender, instance, created, **kwargs):
    if created:
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.ORDER_PLACED,
            message=f"Order {instance.code} placed",
        )
        return

    old_status = getattr(instance, "_activity_old_status", None)
    if old_status == instance.status:
        return

    ActivityService.create(
        target=instance,
        activity_type=ActivityType.ORDER_UPDATED,
        message=f"Order {instance.code} updated to {instance.get_status_display()}",
    )
