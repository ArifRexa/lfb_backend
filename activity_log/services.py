from activity_log.models import ActivityLog


class ActivityService:
    @staticmethod
    def create(
        *,
        actor=None,
        activity_type,
        message,
        metadata=None,
        quote=None,
        invoice=None,
        proposal=None,
    ):
        return ActivityLog.objects.create(
            actor=actor,
            activity_type=activity_type,
            message=message,
            metadata=metadata or {},
            quote=quote,
            invoice=invoice,
            proposal=proposal,
        )