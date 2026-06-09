from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from activity_log.constants import ActivityType
from activity_log.services import ActivityService
from billing.constants import BillStatusChoices
from billing.models import Invoice


@receiver(pre_save, sender=Invoice)
def invoice_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._activity_old_status = None
        return

    try:
        old = Invoice.objects.only("status").get(pk=instance.pk)
        instance._activity_old_status = old.status
    except Invoice.DoesNotExist:
        instance._activity_old_status = None


@receiver(post_save, sender=Invoice)
def invoice_post_save(sender, instance, created, **kwargs):
    if created:
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.INVOICE_GENERATED,
            message=f"Invoice {instance.code} generated",
            metadata={"project_id": instance.project_id},
        )
        return

    old_status = getattr(instance, "_activity_old_status", None)
    if (
        old_status != BillStatusChoices.PAID
        and instance.status == BillStatusChoices.PAID
    ):
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.INVOICE_PAID,
            message=f"Invoice {instance.code} was marked as paid",
        )
