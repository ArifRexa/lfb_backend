from abc import ABC, abstractmethod
from typing import Any

import httpx
from rest_framework.exceptions import ValidationError

from purchase_order.models import Order


class VendorIntegration(ABC):
    base_url: str
    integration_order_id: str | int | None = None
    timeout: float = 30.0
    integration_code: str  # the integration code to use for the integration, saved in the Vendor model's `integration_code` field.

    def __init__(self, integration_order_id: str | int | None = None):
        self.integration_order_id = integration_order_id

    @property
    def auth(self) -> httpx.Auth | tuple[str, str] | None:
        return None

    @property
    def default_headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            auth=self.auth,
            headers=self.default_headers,
            timeout=self.timeout,
        )

    def invoke(self, method: str, endpoint: str = "", *args, **kwargs) -> Any:
        with self._client() as client:
            response = client.request(method.upper(), endpoint, *args, **kwargs)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ValidationError(exc.response.json()) from exc
        except httpx.RequestError as exc:
            raise ValidationError(str(exc)) from exc

        if not response.content:
            return None
        return response.json()

    # @abstractmethod
    def place_order(self, order: Order) -> None:
        pass

    # @abstractmethod
    def get_order_details(self, integration_order_id: str | int | None = None):
        pass

    # @abstractmethod
    def get_order_status(self, integration_order_id: str | int | None = None):
        pass

    # @abstractmethod
    def track_order_delivery(
        self, integration_order_ids: list[str | int] | None = None
    ) -> Any:
        """
        Track the delivery of the order
        """
        pass
