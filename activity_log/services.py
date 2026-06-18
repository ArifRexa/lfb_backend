from activity_log.models import ActivityLog


class ActivityService:
    @staticmethod
    def _resolve_actor(actor=None, target=None):
        if actor is not None:
            return actor
        if target is None:
            return None
        return getattr(target, "updated_by", None) or getattr(target, "created_by", None)

    @classmethod
    def create(
        cls,
        *,
        actor=None,
        target,
        activity_type,
        message,
        metadata=None,
    ):
        return ActivityLog.objects.create(
            actor=cls._resolve_actor(actor, target),
            content_object=target,
            activity_type=activity_type,
            message=message,
            metadata=metadata or {},
        )
