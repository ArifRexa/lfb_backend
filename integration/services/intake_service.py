"""
Intake resolution service for Fireflies meetings.

Handles the three intake actions:
- select_client: Assign meeting to a project, trigger extraction
- pass: Forward intake to other users
- disregard: Mark meeting as disregarded, resolve intake badge
"""

import logging
from typing import Optional

from django.db import transaction

logger = logging.getLogger(__name__)


class IntakeService:
    """
    Resolves intake badges for Fireflies meetings.
    """

    @classmethod
    def select_client(
        cls, meeting_id: int, project_id: int
    ) -> dict:
        """
        Assign a meeting to a project and trigger action item extraction.

        Returns dict with status and next steps.
        """
        from integration.models import FirefliesMeeting
        from project.models import Project

        try:
            meeting = FirefliesMeeting.objects.get(id=meeting_id)
        except FirefliesMeeting.DoesNotExist:
            return {"success": False, "error": f"Meeting {meeting_id} not found"}

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"success": False, "error": f"Project {project_id} not found"}

        with transaction.atomic():
            meeting.project = project
            meeting.status = "processing"
            meeting.save(update_fields=["project", "status"])

            cls._resolve_intake_badges(meeting)

        from integration.tasks import extract_meeting_action_items_task
        extract_meeting_action_items_task.delay(meeting_id)

        logger.info(
            "Intake resolved: meeting %s assigned to project %s (%s)",
            meeting_id, project_id, project.name,
        )
        return {
            "success": True,
            "meeting_id": meeting_id,
            "project_id": project_id,
            "project_name": project.name,
            "status": "processing",
        }

    @classmethod
    def pass_intake(cls, meeting_id: int, user_ids: list[int]) -> dict:
        """
        Forward intake to one or more users.

        Multiple users -> first to assign wins, others auto-dismiss.
        """
        from integration.models import FirefliesMeeting
        from user.models import User

        try:
            meeting = FirefliesMeeting.objects.get(id=meeting_id)
        except FirefliesMeeting.DoesNotExist:
            return {"success": False, "error": f"Meeting {meeting_id} not found"}

        users = list(User.objects.filter(id__in=user_ids, is_active=True))
        if not users:
            return {"success": False, "error": "No valid users found"}

        with transaction.atomic():
            meeting.passed_to.add(*users)

            for user in users:
                cls._create_intake_badge(meeting, user)

            cls._resolve_intake_badges(meeting)

        logger.info(
            "Intake passed: meeting %s forwarded to %d users",
            meeting_id, len(users),
        )
        return {
            "success": True,
            "meeting_id": meeting_id,
            "passed_to": [{"id": u.id, "name": u.name} for u in users],
        }

    @classmethod
    def disregard(cls, meeting_id: int) -> dict:
        """
        Mark meeting as disregarded. Transcript is stored but no action items extracted.
        """
        from integration.models import FirefliesMeeting

        try:
            meeting = FirefliesMeeting.objects.get(id=meeting_id)
        except FirefliesMeeting.DoesNotExist:
            return {"success": False, "error": f"Meeting {meeting_id} not found"}

        with transaction.atomic():
            meeting.status = "disregarded"
            meeting.save(update_fields=["status"])

            cls._resolve_intake_badges(meeting)

        logger.info("Meeting %s disregarded", meeting_id)
        return {
            "success": True,
            "meeting_id": meeting_id,
            "status": "disregarded",
        }

    @classmethod
    def _resolve_intake_badges(cls, meeting):
        """
        Resolve all pending intake ActionItemBadges for this meeting.
        """
        from ai_agents.models import ActionItemBadge

        badges = ActionItemBadge.objects.filter(
            source_meeting=meeting,
            source="fireflies",
            action_status="pending",
            resolved_at__isnull=True,
        )
        for badge in badges:
            badge.resolve(method="bravo", note="Intake resolved")
            badge.action_status = "accepted"
            badge.save(update_fields=["action_status", "resolved_at", "resolution_method", "resolution_note", "updated_at"])

    @classmethod
    def _create_intake_badge(cls, meeting, user) -> Optional["ActionItemBadge"]:
        from django.contrib.contenttypes.models import ContentType

        from ai_agents.models import ActionItemBadge

        ct = ContentType.objects.get_for_model(meeting)
        title = meeting.title or "Untitled Meeting"
        badge = ActionItemBadge.objects.create(
            badge_type="warning",
            description=f"New Fireflies meeting needs client assignment: {title}",
            rule_key="fireflies_intake",
            content_type=ct,
            object_id=meeting.pk,
            owner=user,
            source="fireflies",
            source_meeting=meeting,
            title=f"Intake: {title}",
            action_status="pending",
            priority="medium",
            confidence=1.0,
        )
        logger.info("Created intake badge %s for user %s", badge.id, user.id)
        return badge