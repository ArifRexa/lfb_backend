from __future__ import annotations

import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import requests
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from client.constants import ShipmentStatusChoices
from client.models import Order, Shipment


SHIPSTATION_SHIPMENT_STATUS_MAPPING = {
    "pending": ShipmentStatusChoices.PENDING,
    "processing": ShipmentStatusChoices.PLACED,
    "label_purchased": ShipmentStatusChoices.PLACED,
    "in_transit": ShipmentStatusChoices.IN_TRANSIT,
    "out_for_delivery": ShipmentStatusChoices.OUT_FOR_DELIVERY,
    "delivered": ShipmentStatusChoices.DELIVERED,
    "returned": ShipmentStatusChoices.RETURNED,
}


class Command(BaseCommand):
    help = "Import ShipStation v2 shipments into client.Shipment."

    def add_arguments(self, parser):
        parser.add_argument(
            "--api-key",
            default=os.getenv("SHIPSTATION_API_KEY"),
            help="ShipStation API key. Defaults to SHIPSTATION_API_KEY.",
        )
        parser.add_argument(
            "--api-url",
            default=os.getenv(
                "SHIPSTATION_SHIPMENTS_URL",
                "https://api.shipstation.com/v2/shipments",
            ),
            help="ShipStation v2 shipments URL.",
        )
        parser.add_argument(
            "--created-at-start",
            default="2026-01-01T00:00:00.000Z",
            help="Start timestamp for ShipStation created_at filter.",
        )
        parser.add_argument(
            "--created-at-end",
            default=None,
            help="End timestamp for ShipStation created_at filter. Defaults to now UTC.",
        )
        parser.add_argument(
            "--page-size",
            type=int,
            default=50,
            help="ShipStation page_size.",
        )
        parser.add_argument(
            "--start-page",
            type=int,
            default=1,
            help="First ShipStation page to fetch.",
        )
        parser.add_argument(
            "--max-pages",
            type=int,
            default=None,
            help="Optional maximum number of pages to fetch.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Fetch and map shipments without writing to the database.",
        )
        parser.add_argument(
            "--no-pk-from-shipstation",
            action="store_true",
            help=(
                "Do not use the numeric suffix from shipment_id as Shipment.id. "
                "The full ShipStation id is still saved in shipstation_shipment_id."
            ),
        )

    def handle(self, *args, **options):
        api_key = options["api_key"]
        if not api_key:
            raise CommandError(
                "Missing ShipStation API key. Set SHIPSTATION_API_KEY or pass --api-key."
            )

        created_at_end = options["created_at_end"] or self._current_time_iso()
        page = options["start_page"]
        max_pages = options["max_pages"]
        page_size = options["page_size"]
        dry_run = options["dry_run"]
        use_shipstation_pk = not options["no_pk_from_shipstation"]

        headers = {
            "API-Key": api_key,
            "Content-Type": "application/json",
        }

        counters = {
            "created": 0,
            "updated": 0,
            "dry_run": 0,
            "skipped": 0,
        }
        pages_fetched = 0

        while True:
            params = {
                "sort_by": "created_at",
                "sort_dir": "desc",
                "created_at_start": options["created_at_start"],
                "created_at_end": created_at_end,
                "page": page,
                "page_size": page_size,
            }

            data = self._fetch_shipments(options["api_url"], headers, params)
            shipments = self._extract_shipments(data)
            pages_fetched += 1

            self.stdout.write(
                f"Fetched page {page}: {len(shipments)} shipment(s)."
            )

            if not shipments:
                break

            for ss_shipment in shipments:
                result = self._import_shipment(
                    ss_shipment,
                    dry_run=dry_run,
                    use_shipstation_pk=use_shipstation_pk,
                )
                counters[result] += 1

            if max_pages is not None and pages_fetched >= max_pages:
                break

            total_pages = self._total_pages(data)
            if total_pages is not None and page >= total_pages:
                break

            if len(shipments) < page_size:
                break

            page += 1

        self.stdout.write(
            self.style.SUCCESS(
                "Import finished: "
                f"created={counters['created']}, "
                f"updated={counters['updated']}, "
                f"dry_run={counters['dry_run']}, "
                f"skipped={counters['skipped']}."
            )
        )

    def _fetch_shipments(
        self,
        url: str,
        headers: dict[str, str],
        params: dict[str, Any],
    ) -> dict[str, Any] | list[dict[str, Any]]:
        try:
            response = requests.get(url, headers=headers, params=params, timeout=30)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            response = getattr(exc, "response", None)
            detail = getattr(response, "text", str(exc))
            raise CommandError(f"ShipStation request failed: {detail}") from exc
        except ValueError as exc:
            raise CommandError("ShipStation returned a non-JSON response.") from exc

    def _import_shipment(
        self,
        ss_shipment: dict[str, Any],
        *,
        dry_run: bool,
        use_shipstation_pk: bool,
    ) -> str:
        values = self._map_shipment(
            ss_shipment,
            use_shipstation_pk=use_shipstation_pk,
            create_missing_order=not dry_run,
        )
        lookup = self._find_existing_shipment(values)

        if dry_run:
            shipment_id = ss_shipment.get("shipment_id") or "<missing shipment_id>"
            action = "update" if lookup else "create"
            self.stdout.write(f"DRY RUN: would {action} shipment {shipment_id}")
            return "dry_run"

        try:
            with transaction.atomic():
                if lookup:
                    for field, value in values.items():
                        if field != "id":
                            setattr(lookup, field, value)
                    lookup.save()
                    return "updated"

                shipment = Shipment(**values)
                shipment.save()
                return "created"
        except (IntegrityError, ValidationError, ValueError) as exc:
            shipment_id = ss_shipment.get("shipment_id") or "<missing shipment_id>"
            self.stderr.write(f"Skipped {shipment_id}: {exc}")
            return "skipped"

    def _map_shipment(
        self,
        ss_shipment: dict[str, Any],
        *,
        use_shipstation_pk: bool,
        create_missing_order: bool,
    ) -> dict[str, Any]:
        amount_paid = self._decimal_from_money(ss_shipment.get("amount_paid"))
        shipping_paid = self._decimal_from_money(ss_shipment.get("shipping_paid"))
        tax_paid = self._decimal_from_money(ss_shipment.get("tax_paid"))
        subtotal = amount_paid
        if amount_paid is not None and tax_paid is not None:
            subtotal = amount_paid - tax_paid

        values: dict[str, Any] = {
            "shipstation_shipment_id": self._string_or_blank(
                ss_shipment.get("shipment_id")
            ),
            "is_shipstation_order": True,
        }

        if use_shipstation_pk:
            pk = self._pk_from_shipstation_id(ss_shipment.get("shipment_id"))
            if pk is not None and not self._pk_taken_by_other_shipstation_id(
                pk,
                values["shipstation_shipment_id"],
            ):
                values["id"] = pk

        order = self._resolve_order(
            ss_shipment.get("shipment_number"),
            create_missing=create_missing_order,
        )
        if order:
            values["order"] = order

        status = self._shipment_status(ss_shipment.get("shipment_status"))
        if status:
            values["status"] = status

        ship_via, service = self._ship_via_and_service(ss_shipment.get("service_code"))
        if ship_via:
            values["ship_via"] = ship_via
        if service:
            values["service"] = service

        tracking_number = self._string_or_blank(ss_shipment.get("tracking_number"))
        if tracking_number:
            values["tracking_number"] = tracking_number

        recipient = self._ship_to_name(ss_shipment)
        if recipient:
            values["recipient"] = recipient

        zone = self._string_or_blank(ss_shipment.get("zone"))
        if zone:
            values["zone"] = zone

        if subtotal is not None:
            values["subtotal"] = subtotal
        if shipping_paid is not None:
            values["shipping_amount"] = shipping_paid
        if tax_paid is not None:
            values["tax_amount"] = tax_paid

        return values

    def _find_existing_shipment(
        self,
        values: dict[str, Any],
    ) -> Shipment | None:
        shipstation_id = values.get("shipstation_shipment_id")
        if shipstation_id:
            shipment = Shipment.objects.filter(
                shipstation_shipment_id=shipstation_id
            ).first()
            if shipment:
                return shipment

        tracking_number = values.get("tracking_number")
        if tracking_number:
            shipment = Shipment.objects.filter(tracking_number=tracking_number).first()
            if shipment:
                return shipment

        pk = values.get("id")
        if pk is not None:
            return Shipment.objects.filter(pk=pk).first()

        return None

    def _resolve_order(
        self,
        shipment_number: Any,
        *,
        create_missing: bool,
    ) -> Order | None:
        shipment_number = self._string_or_blank(shipment_number)
        if not shipment_number:
            return None

        if shipment_number.isdigit():
            order_id = int(shipment_number)
            order = Order.objects.filter(pk=order_id).first()
            if order:
                return order
            if create_missing:
                return self._create_order_with_id(order_id)

        order = Order.objects.filter(code=shipment_number).first()
        if order:
            return order

        if shipment_number.isdigit():
            return Order.objects.filter(code=f"CO-{shipment_number.zfill(3)}").first()

        return None

    def _create_order_with_id(self, order_id: int) -> Order | None:
        try:
            Order.objects.bulk_create([Order(id=order_id)], ignore_conflicts=True)
        except (IntegrityError, ValueError) as exc:
            self.stderr.write(f"Could not create Order {order_id}: {exc}")
            return None

        return Order.objects.filter(pk=order_id).first()

    def _shipment_status(self, status: Any) -> str:
        status = self._string_or_blank(status).lower()
        if status in ShipmentStatusChoices.values:
            return status
        return SHIPSTATION_SHIPMENT_STATUS_MAPPING.get(
            status,
            ShipmentStatusChoices.PENDING,
        )

    def _ship_via_and_service(self, service_code: Any) -> tuple[str, str]:
        service_code = self._string_or_blank(service_code)
        if not service_code:
            return "", ""

        if "@" in service_code:
            ship_via, service = service_code.split("@", 1)
            return ship_via.strip(), service.strip()

        if "_" in service_code:
            ship_via, service = service_code.split("_", 1)
            return ship_via.strip(), service.strip()

        return service_code, ""

    def _pk_from_shipstation_id(self, shipment_id: Any) -> int | None:
        shipment_id = self._string_or_blank(shipment_id)
        if not shipment_id:
            return None

        candidate = shipment_id.split("-")[-1]
        if not candidate.isdigit():
            return None

        return int(candidate)

    def _pk_taken_by_other_shipstation_id(
        self,
        pk: int,
        shipstation_id: str,
    ) -> bool:
        existing = Shipment.objects.filter(pk=pk).first()
        if not existing:
            return False
        return bool(
            existing.shipstation_shipment_id
            and existing.shipstation_shipment_id != shipstation_id
        )

    def _decimal_from_money(self, value: Any) -> Decimal | None:
        if isinstance(value, dict):
            value = value.get("amount")

        if value in (None, ""):
            return None

        try:
            return Decimal(str(value)).quantize(Decimal("0.001"))
        except (InvalidOperation, TypeError, ValueError):
            return None

    def _ship_to_name(self, ss_shipment: dict[str, Any]) -> str:
        ship_to = ss_shipment.get("ship_to")
        if not isinstance(ship_to, dict):
            return ""
        return self._string_or_blank(ship_to.get("name"))

    def _string_or_blank(self, value: Any) -> str:
        if value in (None, ""):
            return ""
        return str(value).strip()

    def _extract_shipments(
        self,
        data: dict[str, Any] | list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]

        for key in ("shipments", "data", "results"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]

        return []

    def _total_pages(self, data: dict[str, Any] | list[dict[str, Any]]) -> int | None:
        if not isinstance(data, dict):
            return None

        for key in ("total_pages", "pages"):
            value = data.get(key)
            if isinstance(value, int):
                return value
            if isinstance(value, str) and value.isdigit():
                return int(value)

        return None

    def _current_time_iso(self) -> str:
        return (
            datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
