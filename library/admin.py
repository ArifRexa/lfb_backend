from django.contrib import admin
from django.contrib.contenttypes.admin import GenericTabularInline
from library.models import DesignAsset, Asset


class AssetInline(GenericTabularInline):
    model = Asset
    extra = 1


admin.site.register([Asset, DesignAsset])
