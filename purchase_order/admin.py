from django import forms
from django.contrib import admin

from app.schemas import PackageSchema
from purchase_order.models import (
    Order,
    OrderItem,
    OrderVendorService,
    ReceiveShipment,
    Vendor,
)
from purchase_order.models.receive_shipment import ReceiveShipmentItem
from purchase_order.models.vendor import VendorService, VendorServicePricing


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    autocomplete_fields = ["product", "client", "client_order_item"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("product", "client", "client_order_item")


class OrderVendorServiceInline(admin.TabularInline):
    model = OrderVendorService
    extra = 0
    autocomplete_fields = ["vendor_service"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("vendor_service")


class VendorServicePricingInline(admin.TabularInline):
    model = VendorServicePricing
    extra = 0


class ReceiveShipmentItemInlineForm(forms.ModelForm):
    packages = forms.JSONField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "rows": 6,
                "cols": 60,
                "placeholder": '[{"weight": 1.2, "length": 10.5, "width": 8.0, "height": 3.5}]',
            }
        ),
    )

    class Meta:
        model = ReceiveShipmentItem
        fields = "__all__"

    def clean_packages(self):
        packages = self.cleaned_data.get("packages") or []
        if not isinstance(packages, list):
            raise forms.ValidationError("Packages must be a JSON array.")
        return [PackageSchema.model_validate(pkg).model_dump() for pkg in packages]


class ReceiveShipmentItemInline(admin.TabularInline):
    model = ReceiveShipmentItem
    form = ReceiveShipmentItemInlineForm
    extra = 0
    autocomplete_fields = ["purchase_order_item", "product"]

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == "packages":
            return forms.JSONField(
                required=False,
                widget=forms.Textarea(
                    attrs={
                        "rows": 6,
                        "cols": 60,
                        "placeholder": '[{"weight": 1.2, "length": 10.5, "width": 8.0, "height": 3.5}]',
                    }
                ),
            )
        return super().formfield_for_dbfield(db_field, request, **kwargs)


@admin.register(ReceiveShipment)
class ReceiveShipmentAdmin(admin.ModelAdmin):
    inlines = [ReceiveShipmentItemInline]


@admin.register(Vendor)
class VendorAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "email", "phone_number", "vendor_type")
    search_fields = ("name", "email", "phone_number")


@admin.register(VendorService)
class VendorServiceAdmin(admin.ModelAdmin):
    list_display = ("name", "vendor")
    search_fields = ("name", "vendor__name")
    list_filter = ("vendor",)
    inlines = [VendorServicePricingInline]


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "product", "quantity", "received_quantity")
    search_fields = ("order__code", "product__name", "product__sku")
    autocomplete_fields = ["product", "client", "client_order_item", "order"]
    list_select_related = ["order", "product", "client"]


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "code", "vendor", "created_at", "updated_at")
    search_fields = ("code", "vendor__name")
    list_filter = ("created_at", "updated_at")
    autocomplete_fields = ["vendor", "sale_order"]
    inlines = [OrderVendorServiceInline, OrderItemInline]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("vendor")


@admin.register(OrderVendorService)
class OrderVendorServiceAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "vendor_service")
    search_fields = ("order__code", "vendor_service__name")
    autocomplete_fields = ["order", "vendor_service"]
