import hashlib
import hmac
import json
import logging
import os
from decimal import ROUND_HALF_UP, Decimal

import requests

logger = logging.getLogger(__name__)


# Shipping cost estimation service.
class ShippingEstimator:
    """
    Estimates shipping costs using ShipStation's rate API or weight-based fallback.

    Usage:
        estimator = ShippingEstimator()
        estimate = estimator.estimate(
            weight_oz=160,  # 10 lbs
            destination_zip="37206",
            carrier="fedex",
        )
        # estimate = {"actual_cost": Decimal("45.00"), "carrier": "fedex", ...}

    For quoting integration:
        from quoting.services.pricing_engine import PricingEngine
        engine = PricingEngine()
        shipping = engine.calculate_shipping_markup(estimate["actual_cost"])
        # shipping["client_shipping"] = Decimal("53.75")  # with 15% + $2 markup
    """

    # Fallback rate table (per-pound, by zone/distance bracket)
    # These are approximate rates when ShipStation API is unavailable
    FALLBACK_RATES = {
        "fedex": {
            "base": Decimal("8.50"),
            "per_lb": Decimal("0.65"),
            "min_charge": Decimal("12.00"),
        },
        "ups": {
            "base": Decimal("9.00"),
            "per_lb": Decimal("0.70"),
            "min_charge": Decimal("12.50"),
        },
        "usps": {
            "base": Decimal("7.00"),
            "per_lb": Decimal("0.55"),
            "min_charge": Decimal("8.00"),
        },
    }

    def estimate(
        self,
        weight_oz: float,
        destination_zip: str = "",
        origin_zip: str = "38126",  # LFB Memphis warehouse
        carrier: str = "fedex",
        length: float = 0,
        width: float = 0,
        height: float = 0,
    ) -> dict:
        """
        Estimate shipping cost.

        Tries ShipStation rate API first, falls back to weight-based calculation.
        """
        # Try ShipStation rate API
        try:
            ss_estimate = self._get_shipstation_rate(
                weight_oz=weight_oz,
                origin_zip=origin_zip,
                destination_zip=destination_zip,
                carrier=carrier,
                length=length,
                width=width,
                height=height,
            )
            if ss_estimate:
                return ss_estimate
        except Exception as e:
            logger.warning(f"ShipStation rate API failed, using fallback: {e}")

        # Fallback calculation
        return self._fallback_estimate(
            weight_oz=weight_oz,
            carrier=carrier,
        )

    def _get_shipstation_rate(
        self,
        weight_oz: float,
        origin_zip: str,
        destination_zip: str,
        carrier: str,
        length: float,
        width: float,
        height: float,
    ) -> dict | None:
        """
        Get rate from ShipStation v2 API.

        POST /v2/rates
        """
        api_key = os.getenv("SHIPSTATION_V2_API_KEY")
        api_url = os.getenv("SHIPSTATION_API_URL", "https://api.shipstation.com")

        if not api_key or not destination_zip:
            return None

        # Map carrier names to ShipStation carrier codes
        carrier_map = {
            "fedex": "se-fedex",
            "ups": "se-ups",
            "usps": "se-usps",
        }
        carrier_code = carrier_map.get(carrier.lower(), carrier)

        payload = {
            "carrier_ids": [carrier_code],
            "from_postal_code": origin_zip,
            "from_country_code": "US",
            "to_postal_code": destination_zip,
            "to_country_code": "US",
            "weight": {
                "value": weight_oz,
                "unit": "ounce",
            },
            "confirmation": "none",
            "address_residential_indicator": "unknown",
        }

        if length and width and height:
            payload["dimensions"] = {
                "length": length,
                "width": width,
                "height": height,
                "unit": "inch",
            }

        headers = {
            "Content-Type": "application/json",
            "api-key": api_key,
        }

        response = requests.post(
            f"{api_url}/v2/rates", json=payload, headers=headers, timeout=15
        )
        response.raise_for_status()
        data = response.json()

        rates = data.get("rate_response", {}).get("rates", [])
        if not rates:
            return None

        # Pick the cheapest rate
        cheapest = min(
            rates, key=lambda r: float(r.get("shipping_amount", {}).get("amount", 999))
        )
        amount = Decimal(str(cheapest["shipping_amount"]["amount"]))

        return {
            "actual_cost": amount,
            "carrier": carrier,
            "service": cheapest.get("service_type", ""),
            "estimated_days": cheapest.get("delivery_days"),
            "source": "shipstation_api",
            "weight_oz": weight_oz,
        }

    def _fallback_estimate(self, weight_oz: float, carrier: str = "fedex") -> dict:
        """Weight-based fallback estimate when API is unavailable."""
        rates = self.FALLBACK_RATES.get(carrier.lower(), self.FALLBACK_RATES["fedex"])
        weight_lbs = Decimal(str(weight_oz)) / 16

        cost = rates["base"] + (rates["per_lb"] * weight_lbs)
        cost = max(cost, rates["min_charge"])
        cost = cost.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

        return {
            "actual_cost": cost,
            "carrier": carrier,
            "service": "estimated (fallback)",
            "estimated_days": None,
            "source": "weight_fallback",
            "weight_oz": weight_oz,
        }

    def estimate_for_quote_items(
        self,
        items: list[dict],
        destination_zip: str = "",
        carrier: str = "fedex",
    ) -> dict:
        """
        Estimate shipping for a list of quote line items.

        Each item should have: {"quantity": int, "weight_oz_per_unit": float}
        If weight is unknown, uses default of 6oz per unit (typical t-shirt).
        """
        DEFAULT_WEIGHT_OZ = 6.0  # typical t-shirt weight

        total_weight = sum(
            item.get("quantity", 1) * item.get("weight_oz_per_unit", DEFAULT_WEIGHT_OZ)
            for item in items
        )

        return self.estimate(
            weight_oz=total_weight,
            destination_zip=destination_zip,
            carrier=carrier,
        )
