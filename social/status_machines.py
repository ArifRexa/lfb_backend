"""
apps/social/status_machines.py

Status transition helpers for all S-workstream entities.

Each transition function validates the move and fires the right side effects
(Slack pings, downstream object creation, etc.).
"""
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from .models import (
    Concept, ConceptBatch, Shoot, ContentItem,
    StaticDesignBrief, ClientFeed,
)


class InvalidTransition(Exception):
    pass


# === Concept transitions ===

CONCEPT_TRANSITIONS = {
    'raw_idea': {'scoped'},
    'scoped': {'preview_ready', 'raw_idea'},
    'preview_ready': {'sent', 'scoped'},
    'sent': {'selected', 'rejected', 'deferred'},
    'selected': {'captured'},
    'captured': {'deployed'},
    'rejected': {'archived'},
    'deferred': {'archived', 'raw_idea'},
    'deployed': set(),
    'archived': set(),
}


def transition_concept(concept: Concept, to_status: str, **kwargs) -> Concept:
    """Move a Concept to a new status with validation and side effects."""
    from_status = concept.status
    allowed = CONCEPT_TRANSITIONS.get(from_status, set())

    if to_status not in allowed:
        raise InvalidTransition(
            f"Cannot transition Concept #{concept.pk} from {from_status} to {to_status}. "
            f"Allowed: {allowed}"
        )

    if to_status == 'scoped' and not concept.direction:
        raise InvalidTransition("Cannot scope without direction text")
    if to_status == 'preview_ready' and not concept.preview_asset_url:
        raise InvalidTransition("Cannot mark preview_ready without preview_asset_url")

    concept.status = to_status
    if 'comment' in kwargs:
        concept.client_comment = kwargs['comment']

    concept.save()
    _fire_concept_side_effects(concept, from_status, to_status, **kwargs)
    return concept


def _fire_concept_side_effects(concept, from_status, to_status, **kwargs):
    """Side effects on concept transitions."""
    from .notifications import notify_slack_social

    if from_status == 'preview_ready' and to_status == 'sent':
        notify_slack_social(
            f":outbox_tray: Concept '{concept.title}' sent to {concept.client.name} for review."
        )

    if to_status == 'selected':
        notify_slack_social(
            f":white_check_mark: {concept.client.name} selected '{concept.title}'."
        )
        if concept.format in ('carousel', 'story', 'static_grid'):
            _create_design_brief_from_concept(concept)

    if to_status == 'rejected':
        notify_slack_social(
            f":x: {concept.client.name} rejected '{concept.title}'."
        )

    if to_status == 'deferred':
        notify_slack_social(
            f":hourglass: {concept.client.name} deferred '{concept.title}'."
        )

    if to_status == 'captured':
        _create_content_item_from_concept(concept, **kwargs)

    if to_status == 'deployed':
        ClientFeed.objects.create(
            client=concept.client,
            event_type='content_deployed',
            title=f"New post: {concept.title}",
            body=f"Live now on {', '.join(concept.platforms)}",
            content_type=ContentType.objects.get_for_model(Concept),
            object_id=concept.pk,
        )


def _create_design_brief_from_concept(concept):
    """When a static/carousel concept is selected, auto-create a brief for Mariel."""
    from datetime import timedelta

    specs = {
        'carousel': '5-slide IG carousel, 1080x1350. Plus Story adaptation 1080x1920.',
        'story': '1080x1920 IG Story. Single frame or 2-3 frame sequence.',
        'static_grid': '1080x1080 IG grid post.',
    }

    StaticDesignBrief.objects.create(
        parent_concept=concept,
        client=concept.client,
        title=concept.title,
        deliverable_spec=specs.get(concept.format, 'See concept direction.'),
        direction=concept.direction,
        due_date=timezone.now().date() + timedelta(days=2),
        requester=concept.proposed_by,
        status='queued',
    )


def _create_content_item_from_concept(concept, **kwargs):
    """When a concept is captured (shoot complete), create draft ContentItems for deployment."""
    for platform in concept.platforms:
        ContentItem.objects.create(
            client=concept.client,
            concept=concept,
            title=concept.title,
            platform=platform,
            scheduled_at=kwargs.get('scheduled_at') or timezone.now(),
            owner=kwargs.get('owner') or concept.proposed_by,
            status='draft',
        )


# === Shoot transitions ===

SHOOT_TRANSITIONS = {
    'scheduled': {'in_prep', 'cancelled'},
    'in_prep': {'ready', 'cancelled'},
    'ready': {'captured', 'cancelled'},
    'captured': {'assets_uploaded'},
    'assets_uploaded': {'complete'},
    'complete': set(),
    'cancelled': set(),
}


def transition_shoot(shoot: Shoot, to_status: str, **kwargs) -> Shoot:
    from_status = shoot.status
    allowed = SHOOT_TRANSITIONS.get(from_status, set())

    if to_status not in allowed:
        raise InvalidTransition(
            f"Cannot transition Shoot #{shoot.pk} from {from_status} to {to_status}."
        )

    shoot.status = to_status
    shoot.save()

    _fire_shoot_side_effects(shoot, from_status, to_status, **kwargs)
    return shoot


def _fire_shoot_side_effects(shoot, from_status, to_status, **kwargs):
    from .notifications import notify_slack_social

    if to_status == 'captured':
        for concept in shoot.concepts.filter(status='selected'):
            transition_concept(concept, 'captured', **kwargs)
        notify_slack_social(
            f":camera: Shoot complete for {shoot.client.name} on {shoot.date}."
        )


# === ContentItem transitions ===

CONTENT_TRANSITIONS = {
    'draft': {'scheduled'},
    'scheduled': {'in_production', 'draft'},
    'in_production': {'ready_to_deploy', 'scheduled'},
    'ready_to_deploy': {'deployed', 'pending_client_review', 'in_production'},
    'pending_client_review': {'deployed', 'in_production'},
    'deployed': set(),
}


def transition_content_item(item: ContentItem, to_status: str, **kwargs) -> ContentItem:
    from_status = item.status
    allowed = CONTENT_TRANSITIONS.get(from_status, set())

    if to_status not in allowed:
        raise InvalidTransition(
            f"Cannot transition ContentItem #{item.pk} from {from_status} to {to_status}."
        )

    item.status = to_status
    if 'deployed_asset_url' in kwargs:
        item.deployed_asset_url = kwargs['deployed_asset_url']
    if 'deployed_platform_id' in kwargs:
        item.deployed_platform_id = kwargs['deployed_platform_id']

    item.save()
    _fire_content_item_side_effects(item, from_status, to_status, **kwargs)
    return item


def _fire_content_item_side_effects(item, from_status, to_status, **kwargs):
    from .notifications import notify_slack_social

    if to_status == 'deployed':
        ClientFeed.objects.create(
            client=item.client,
            event_type='content_deployed',
            title=f"New content live: {item.title}",
            body=f"Live now on {item.platform}",
            content_type=ContentType.objects.get_for_model(ContentItem),
            object_id=item.pk,
        )
        notify_slack_social(
            f":rocket: '{item.title}' deployed to {item.platform} for {item.client.name}."
        )


# === StaticDesignBrief transitions ===

BRIEF_TRANSITIONS = {
    'queued': {'in_progress'},
    'in_progress': {'review', 'queued'},
    'review': {'delivered', 'in_progress'},
    'delivered': set(),
}


def transition_design_brief(brief: StaticDesignBrief, to_status: str, **kwargs) -> StaticDesignBrief:
    from_status = brief.status
    allowed = BRIEF_TRANSITIONS.get(from_status, set())

    if to_status not in allowed:
        raise InvalidTransition(
            f"Cannot transition Brief #{brief.pk} from {from_status} to {to_status}."
        )

    brief.status = to_status

    if to_status == 'in_progress' and from_status == 'queued':
        brief.assigned_to = kwargs.get('assigned_to')

    if to_status == 'review' and 'final_asset_url' in kwargs:
        brief.final_asset_url = kwargs['final_asset_url']

    if to_status == 'in_progress' and from_status == 'review':
        brief.revision_history.append({
            'at': timezone.now().isoformat(),
            'by': kwargs.get('by_user_id'),
            'comment': kwargs.get('comment', ''),
        })

    brief.save()
    _fire_brief_side_effects(brief, from_status, to_status, **kwargs)
    return brief


def _fire_brief_side_effects(brief, from_status, to_status, **kwargs):
    from .notifications import notify_slack_social

    if from_status == 'queued' and to_status == 'in_progress':
        notify_slack_social(
            f":art: {brief.assigned_to} started brief '{brief.title}' for {brief.client.name}."
        )

    if to_status == 'delivered':
        notify_slack_social(
            f":sparkles: '{brief.title}' delivered. Linking to ContentItem."
        )
        if brief.parent_concept:
            content_items = brief.parent_concept.content_items.all()
            for ci in content_items:
                ci.deliverable_asset_url = brief.final_asset_url
                ci.save()


# === ConceptBatch transitions ===

BATCH_TRANSITIONS = {
    'drafting': {'sent'},
    'sent': {'client_reviewing'},
    'client_reviewing': {'finalized', 'revision_requested'},
    'revision_requested': {'sent'},
    'finalized': set(),
}


def transition_batch(batch: ConceptBatch, to_status: str, **kwargs) -> ConceptBatch:
    from_status = batch.status
    allowed = BATCH_TRANSITIONS.get(from_status, set())

    if to_status not in allowed:
        raise InvalidTransition(
            f"Cannot transition Batch #{batch.pk} from {from_status} to {to_status}."
        )

    batch.status = to_status
    batch.save()

    return batch
