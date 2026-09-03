from django.core.management.base import BaseCommand

from client.integrations.shipstation import ShipstationWebhook


class Command(BaseCommand):
    help = "Ensure Scout ShipStation webhooks exist (shipment_created_v2, track_event_v2, label_created_v2)."

    def handle(self, *args, **options):
        ShipstationWebhook.ensure_shipstation_webhook_exists()
        self.stdout.write(self.style.SUCCESS("ShipStation webhooks ensured."))
