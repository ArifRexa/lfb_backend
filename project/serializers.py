from app.utils.mixins.serializers import BaseModelSerializer
from project.models import Project


class ProjectSerializer(BaseModelSerializer):
    class Meta:
        model = Project
        fields = "__all__"
        extra_kwargs = {
            "pending_at": {"read_only": True},
            "owner_approved_at": {"read_only": True},
            "in_progress_at": {"read_only": True},
            "review_at": {"read_only": True},
            "revision_at": {"read_only": True},
            "approved_at": {"read_only": True},
            "completed_at": {"read_only": True},
            "cancelled_at": {"read_only": True},
        }
