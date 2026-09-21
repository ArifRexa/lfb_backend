"""
Badge Auto-Resolution via Django Signals.

When a model is saved, badge evaluation is dispatched in one of three modes
controlled by ``settings.BADGE_EVALUATION_MODE``:

    "async" (default) — schedule a Celery task via transaction.on_commit so
                        evaluation runs OUTSIDE the user's request and ONLY
                        after the user's transaction has successfully
                        committed. Badge errors here can never break the
                        user-facing action.

    "sync"            — run the engine in-process via transaction.on_commit.
                        Still post-commit, so the user's save is safe even
                        if the engine raises. Useful in tests, shells, and
                        environments without a Celery worker.

    "off"             — dispatch nothing. Emergency kill switch.

Isolation contract: under no mode and no exception path may a badge failure
propagate into the user's request thread. Every dispatch is wrapped in a
double try/except so even a misconfigured Celery broker simply logs and
moves on.
"""

import logging

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


def _dispatch_badge_evaluation(instance):
    """Schedule badge evaluation for ``instance`` according to the mode.

    NEVER raises. NEVER blocks the request thread. Always called from a
    post_save signal where the only contract is "fire and forget".
    """
    mode = getattr(settings, "BADGE_EVALUATION_MODE", "async")
    if mode == "off":
        return

    app_label = instance._meta.app_label
    model_name = instance._meta.model_name
    pk = instance.pk

    # Capture identity into closure args (don't keep instance reference —
    # by the time on_commit fires the instance may already be GC'd).
    if mode == "sync":
        def _run():
            try:
                from django.apps import apps
                from ai_agents.services.badge_rules import BadgeRulesEngine

                model_cls = apps.get_model(app_label, model_name)
                obj = model_cls.objects.filter(pk=pk).first()
                if obj is None:
                    return
                # Signals fire only real-time rules; periodic rules are
                # owned by the daily Celery sweep so they don't run on
                # every save (would create churn / duplicate work).
                BadgeRulesEngine().evaluate_object(obj, timing="real-time")
            except Exception:
                logger.exception(
                    "Badge sync evaluation failed for %s.%s pk=%s",
                    app_label, model_name, pk,
                )

        try:
            transaction.on_commit(_run)
        except Exception:
            logger.exception(
                "Failed to register on_commit for badge sync eval (%s.%s pk=%s)",
                app_label, model_name, pk,
            )
        return

    # Default: async via Celery
    def _dispatch():
        try:
            from ai_agents.tasks import evaluate_badges_for_object
            # Pass timing="real-time" so the Celery worker only fires
            # real-time rules; periodic ones run from scan_periodic_badges.
            evaluate_badges_for_object.delay(
                app_label, model_name, pk, timing="real-time",
            )
        except Exception:
            # Broker unreachable, serializer error, anything — don't let it
            # bubble. This callback runs in the request thread immediately
            # after commit, so a raise here would surface as a 500.
            logger.exception(
                "Failed to dispatch badge evaluation Celery task for "
                "%s.%s pk=%s",
                app_label, model_name, pk,
            )

    try:
        transaction.on_commit(_dispatch)
    except Exception:
        logger.exception(
            "Failed to register on_commit for badge async dispatch "
            "(%s.%s pk=%s)",
            app_label, model_name, pk,
        )


def _safe_signal_handler(instance):
    """Outermost safety net for the post_save receivers themselves.

    Even ``_dispatch_badge_evaluation`` is wrapped here in case future
    edits introduce code paths that could raise before reaching the
    inner guards. The user's save MUST always complete.
    """
    try:
        _dispatch_badge_evaluation(instance)
    except Exception:
        logger.exception(
            "Badge signal handler failed for %s pk=%s",
            getattr(instance, "_meta", None) and instance._meta.label,
            getattr(instance, "pk", None),
        )


@receiver(post_save, sender="project.Project")
def evaluate_project_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="project.Task")
def evaluate_task_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="project.TimeTracker")
def evaluate_task_badges_on_time_tracker(sender, instance, **kwargs):
    from django.apps import apps

    Task = apps.get_model("project", "Task")
    task = Task.objects.filter(pk=instance.task_id).first()
    if task is not None:
        _safe_signal_handler(task)


@receiver(post_save, sender="purchase_order.Order")
def evaluate_po_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="billing.Bill")
def evaluate_bill_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="client.Order")
def evaluate_client_order_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="inventory.Product")
def evaluate_product_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="project.ProjectProposal")
def evaluate_proposal_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="client.OnboardingChecklist")
def evaluate_onboarding_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="quoting.Quote")
def evaluate_quote_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="purchase_order.Vendor")
def evaluate_vendor_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="client.Shipment")
def evaluate_shipment_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="client.ClientProfile")
def evaluate_clientprofile_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="integration.GmailEmail")
def evaluate_gmailemail_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="project.Opportunity")
def evaluate_opportunity_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="social.ContentItem")
def evaluate_contentitem_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="social.ConceptBatch")
def evaluate_conceptbatch_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="social.Shoot")
def evaluate_shoot_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


@receiver(post_save, sender="ai_agents.WorkflowDraft")
def evaluate_workflowdraft_badges(sender, instance, **kwargs):
    _safe_signal_handler(instance)


# ---------------------------------------------------------------------------
# Schema embedding auto-sync on migration
# ---------------------------------------------------------------------------

from django.db.models.signals import post_migrate


@receiver(post_migrate)
def sync_schema_embeddings_on_migrate(sender, **kwargs):
    """Keep schema embeddings fresh after every migration run.
    Only runs when the ai_agents app is migrated to avoid firing once per installed app.
    """
    if getattr(sender, "name", None) != "ai_agents":
        return
    try:
        from ai_agents.reporting.schema.sync import SchemaEmbeddingSyncService
        SchemaEmbeddingSyncService().sync()
    except Exception:
        pass  # Never block migrations
