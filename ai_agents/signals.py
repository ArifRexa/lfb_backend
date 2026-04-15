"""
Badge Auto-Resolution via Django Signals.

When a model is saved, the BadgeRulesEngine re-evaluates all applicable rules:
- Creates badges where a condition is now failing
- Auto-resolves badges where the condition is now passing
"""

import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


@receiver(post_save, sender="project.Project")
def evaluate_project_badges(sender, instance, **kwargs):
    """Re-evaluate project badges when project is saved."""
    from ai_agents.services.badge_rules import BadgeRulesEngine

    try:
        engine = BadgeRulesEngine()
        created, resolved = engine.evaluate_object(instance)
        if created or resolved:
            logger.info(
                "Project %s badges: %d created, %d resolved",
                instance.pk, len(created), len(resolved),
            )
    except Exception:
        logger.exception("Error evaluating badges for Project pk=%s", instance.pk)


@receiver(post_save, sender="project.Task")
def evaluate_task_badges(sender, instance, **kwargs):
    """Re-evaluate task badges when task is saved."""
    from ai_agents.services.badge_rules import BadgeRulesEngine

    try:
        engine = BadgeRulesEngine()
        created, resolved = engine.evaluate_object(instance)
        if created or resolved:
            logger.info(
                "Task %s badges: %d created, %d resolved",
                instance.pk, len(created), len(resolved),
            )
    except Exception:
        logger.exception("Error evaluating badges for Task pk=%s", instance.pk)


@receiver(post_save, sender="purchase_order.Order")
def evaluate_po_badges(sender, instance, **kwargs):
    """Re-evaluate PO badges when order is saved."""
    from ai_agents.services.badge_rules import BadgeRulesEngine

    try:
        engine = BadgeRulesEngine()
        created, resolved = engine.evaluate_object(instance)
        if created or resolved:
            logger.info(
                "PO %s badges: %d created, %d resolved",
                instance.pk, len(created), len(resolved),
            )
    except Exception:
        logger.exception("Error evaluating badges for PO pk=%s", instance.pk)


@receiver(post_save, sender="billing.Bill")
def evaluate_bill_badges(sender, instance, **kwargs):
    """Re-evaluate bill/invoice badges when bill is saved."""
    from ai_agents.services.badge_rules import BadgeRulesEngine

    try:
        engine = BadgeRulesEngine()
        created, resolved = engine.evaluate_object(instance)
        if created or resolved:
            logger.info(
                "Bill %s badges: %d created, %d resolved",
                instance.pk, len(created), len(resolved),
            )
    except Exception:
        logger.exception("Error evaluating badges for Bill pk=%s", instance.pk)


@receiver(post_save, sender="client.Order")
def evaluate_client_order_badges(sender, instance, **kwargs):
    """Re-evaluate Client Order (CO) badges when a CO is saved."""
    from ai_agents.services.badge_rules import BadgeRulesEngine

    try:
        engine = BadgeRulesEngine()
        created, resolved = engine.evaluate_object(instance)
        if created or resolved:
            logger.info(
                "CO %s badges: %d created, %d resolved",
                instance.pk, len(created), len(resolved),
            )
    except Exception:
        logger.exception("Error evaluating badges for CO pk=%s", instance.pk)


@receiver(post_save, sender="inventory.Product")
def evaluate_product_badges(sender, instance, **kwargs):
    """Re-evaluate Product (inventory) badges when a product is saved."""
    from ai_agents.services.badge_rules import BadgeRulesEngine

    try:
        engine = BadgeRulesEngine()
        created, resolved = engine.evaluate_object(instance)
        if created or resolved:
            logger.info(
                "Product %s badges: %d created, %d resolved",
                instance.pk, len(created), len(resolved),
            )
    except Exception:
        logger.exception("Error evaluating badges for Product pk=%s", instance.pk)
