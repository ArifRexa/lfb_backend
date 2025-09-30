from django.contrib import admin

from library.models import DesignAsset, Asset

admin.site.register([Asset, DesignAsset])
