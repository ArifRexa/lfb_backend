# utils/schemas.py
from allauth.utils import ImproperlyConfigured
from drf_spectacular.extensions import OpenApiFilterExtension
from drf_spectacular.openapi import AutoSchema


class CustomAutoSchema(AutoSchema):
    """
    Extend DRF Spectacular schema so that filterset_class is respected
    even for retrieve actions — but only if filterset_class is explicitly declared.
    Skips invalid/mismatched filtersets gracefully.
    """

    def _get_filter_parameters(self):
        params = super()._get_filter_parameters()
        action = getattr(self.view, "action", None)
        for filter_backend in self.get_filter_backends():
            if action and self.view.detail and self.view.filterset_class:
                filter_extension = OpenApiFilterExtension.get_match(filter_backend)
                if filter_extension:
                    params += filter_extension.get_schema_operation_parameters(self)
        return params
