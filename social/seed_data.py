"""
_scaffold/seed_data.py

Creates Hattie B's test data for development.

Run:
    python manage.py shell < _scaffold/seed_data.py

Assumes you have at least one Client with name='Hattie B's' and one staff User.
"""
from datetime import date, datetime, time, timedelta
from django.utils import timezone

from social.models import (
    Concept, ConceptBatch, Shoot, ShootCrew,
    ContentItem, StaticDesignBrief,
)


def seed_hattie_bs():
    from apps.client.models import Client
    from apps.users.models import User

    client = Client.objects.filter(name__icontains="Hattie").first()
    will = User.objects.filter(first_name__icontains="Will").first() or User.objects.first()
    zach = User.objects.filter(first_name__icontains="Zach").first() or User.objects.first()
    carter = User.objects.filter(first_name__icontains="Carter").first() or User.objects.first()

    if not client:
        print("ERROR: need a Hattie B's Client to seed S-workstream test data.")
        return

    next_monday = timezone.now().date() + timedelta(days=(7 - timezone.now().weekday()))

    batch, _ = ConceptBatch.objects.get_or_create(
        client=client,
        week_of=next_monday,
        defaults={
            'status': 'sent',
            'sent_at': timezone.now(),
            'deadline': timezone.now() + timedelta(days=3),
        },
    )

    concepts = [
        ('Order Up', 'Counter-cam reel of food hits, name called, hands grab.', 'reel', ['ig_reel', 'tiktok'], 'sent', will),
        ('Hot Chicken 101', 'Kitchen tight: seasoning, frying, plating. Craftsmanship angle for food.', 'reel', ['ig_reel'], 'sent', zach),
        ('Trainer Shirt Drop', 'Static + Reel combo for the trainer shirt drop. Memphis feel.', 'static_grid', ['ig_grid'], 'sent', will),
        ('Spring Menu Tease', '5-slide carousel of new spring menu items. Bright styling.', 'carousel', ['ig_carousel'], 'sent', carter),
        ('UGC Push - Bring the Heat', 'Repost campaign asking fans to share spice level reactions.', 'story', ['ig_story'], 'sent', will),
    ]

    for title, desc, fmt, platforms, item_status, proposed_by in concepts:
        Concept.objects.get_or_create(
            client=client,
            title=title,
            defaults={
                'description': desc,
                'format': fmt,
                'platforms': platforms,
                'status': item_status,
                'batch': batch,
                'proposed_by': proposed_by,
                'preview_asset_url': 'https://placeholder.example.com/preview.jpg',
            },
        )

    library = [
        ('Day in the Life - Line Cook', 'Themed around staff stories.', 'reel', 'deferred'),
        ('Music Spotlight - Memphis', 'Local musician + meal pairing.', 'reel', 'rejected'),
        ('Spice Level Reactions', 'Customer first-bite reactions.', 'reel', 'deferred'),
    ]
    for title, desc, fmt, item_status in library:
        status_defaults = {
            'description': desc,
            'format': fmt,
            'platforms': ['ig_reel'],
            'status': item_status,
            'proposed_by': will,
        }
        stamped_at = timezone.now() - timedelta(days=45)
        if item_status == 'rejected':
            status_defaults['rejected_at'] = stamped_at
        else:
            status_defaults['deferred_at'] = stamped_at
        Concept.objects.get_or_create(
            client=client,
            title=title,
            defaults=status_defaults,
        )

    shoot, _ = Shoot.objects.get_or_create(
        client=client,
        date=next_monday + timedelta(days=2),
        defaults={
            'start_time': time(9, 0),
            'end_time': time(16, 0),
            'location': "Hattie B's Midtown",
            'location_address': "596 S Cooper St, Memphis, TN",
            'status': 'in_prep',
        },
    )

    ShootCrew.objects.get_or_create(shoot=shoot, member=zach, defaults={'role_label': 'Lead shooter'})
    ShootCrew.objects.get_or_create(shoot=shoot, member=carter, defaults={'role_label': 'Video'})

    content_items = [
        ('Spring Menu Tease - 5-slide carousel', 'ig_carousel', next_monday - timedelta(days=10), 'deployed'),
        ('Kitchen BTS - chicken prep reel', 'ig_reel', next_monday - timedelta(days=7), 'deployed'),
        ('Promo - 50% off weekday lunch', 'ig_story', next_monday - timedelta(days=4), 'in_production'),
        ('Order Up - counter-cam reel', 'ig_reel', next_monday + timedelta(days=2), 'in_production'),
        ('Trainer Shirt Drop - launch post', 'ig_grid', next_monday + timedelta(days=5), 'scheduled'),
    ]
    spring_concept = Concept.objects.filter(client=client, title='Spring Menu Tease').first()
    for title, platform, scheduled_date, item_status in content_items:
        scheduled_at = datetime.combine(scheduled_date, time(10, 0))
        scheduled_at = timezone.make_aware(scheduled_at)
        ContentItem.objects.get_or_create(
            client=client,
            title=title,
            defaults={
                'concept': spring_concept,
                'platform': platform,
                'scheduled_at': scheduled_at,
                'owner': will,
                'status': item_status,
                'deployed_at': scheduled_at if item_status == 'deployed' else None,
            },
        )

    carousel_concept = Concept.objects.filter(client=client, format='carousel').first()
    if carousel_concept:
        StaticDesignBrief.objects.get_or_create(
            parent_concept=carousel_concept,
            defaults={
                'client': client,
                'title': f'Brief: {carousel_concept.title}',
                'deliverable_spec': '5-slide IG carousel, 1080x1350. Plus Story adaptation 1080x1920.',
                'direction': 'Bright food-forward styling. Hero shot per slide. Brand serif headlines.',
                'due_date': next_monday + timedelta(days=4),
                'deploy_date': next_monday + timedelta(days=5),
                'requester': will,
                'status': 'queued',
            },
        )

    print(f"Seeded social test data for {client.name}.")
    print(f"  Concepts: {Concept.objects.filter(client=client).count()}")
    print(f"  Batches: {ConceptBatch.objects.filter(client=client).count()}")
    print(f"  Shoots: {Shoot.objects.filter(client=client).count()}")
    print(f"  ContentItems: {ContentItem.objects.filter(client=client).count()}")
    print(f"  StaticDesignBriefs: {StaticDesignBrief.objects.filter(client=client).count()}")


seed_hattie_bs()
