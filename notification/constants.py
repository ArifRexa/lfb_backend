from django.db.models import Model
from django.db.models.enums import TextChoices

from typing import Type

from django.template import Context, Template


class NotificationTypeChoices(TextChoices):
    PROJECT_CREATED = "project_created", "Project Created"
    PROJECT_STATUS_UPDATED = "project_status_updated", "Project Status Updated"

    PROJECT_REVISION = "project_revision", "Project Revision"
    PROJECT_REJECTED = "project_rejected", "Project Rejected"

    TASK_ASSIGNED = "task_assigned", "Task Assigned"
    TASK_STATUS_UPDATED = "task_status_updated", "Task Status Updated"

    LOW_STOCK_ALERT = "low_stock_alert", "Low Stock Alert"
    AI_SALES_ORDER_CREATED = "ai_sales_order_created", "AI Sales Order Created"
    USER_MENTIONED = "user_mentioned", "User Mentioned"

    NEW_COMMENT = "new_comment", "New Comment"

    BADGE_DIGEST = "badge_digest", "Badge Digest"
    BADGE_ESCALATION = "badge_escalation", "Badge Escalation"

    OTHER = "other", "Other"

    @classmethod
    def get_template_text(
        cls, notification_type: Type["NotificationTypeChoices"] | None = None
    ):
        # type_templates[notification_type][0] = title, type_templates[notification_type][1] = message
        type_templates = {
            NotificationTypeChoices.TASK_ASSIGNED: (
                Template("Hey, {{name}}! New task assigned to you"),
                Template("Task: {{task_name}}"),
            ),
            NotificationTypeChoices.LOW_STOCK_ALERT: (
                Template("Inventory alert for {{product_name}}"),
                Template(
                    "Current stock ({{current_quantity}}) is below the alert threshold {{threshold}}."
                ),
            ),
            NotificationTypeChoices.USER_MENTIONED: (
                Template("You were mentioned in a comment"),
                Template(
                    "{{comment_author}} mentioned you in a comment on {{content_type}}: {{content_title}}"
                ),
            ),
            NotificationTypeChoices.TASK_STATUS_UPDATED: (
                Template("Status update for task: {{task_name}}"),
                Template(
                    "The status of task '{{task_name}}' has been set to {{new_status}}."
                ),
            ),
        }
        if notification_type:
            return type_templates.get(notification_type, "")
        return type_templates
