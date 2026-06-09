from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from activity_log.constants import ActivityType
from activity_log.services import ActivityService
from quoting.models import Proposal, ProposalStatusChoices


@receiver(pre_save, sender=Proposal)
def proposal_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._activity_old_status = None
        return

    try:
        old = Proposal.objects.only("status").get(pk=instance.pk)
        instance._activity_old_status = old.status
    except Proposal.DoesNotExist:
        instance._activity_old_status = None


@receiver(post_save, sender=Proposal)
def proposal_post_save(sender, instance, created, **kwargs):
    if created:
        return

    old_status = getattr(instance, "_activity_old_status", None)
    if old_status == instance.status:
        return

    quote_code = instance.quote.code if instance.quote_id else str(instance.pk)

    if (
        old_status != ProposalStatusChoices.SENT
        and instance.status == ProposalStatusChoices.SENT
    ):
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.PROPOSAL_SENT,
            message=f"Proposal for quote {quote_code} sent",
        )
        return

    if (
        old_status != ProposalStatusChoices.APPROVED
        and instance.status == ProposalStatusChoices.APPROVED
    ):
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.PROPOSAL_APPROVED,
            message=f"Proposal for quote {quote_code} approved",
        )
        return

    if (
        old_status != ProposalStatusChoices.REJECTED
        and instance.status == ProposalStatusChoices.REJECTED
    ):
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.PROPOSAL_REJECTED,
            message=f"Proposal for quote {quote_code} rejected",
        )
