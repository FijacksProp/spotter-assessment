from django.contrib import admin

from .models import FuelStation, USCity


@admin.register(FuelStation)
class FuelStationAdmin(admin.ModelAdmin):
    list_display = ('opis_id', 'name', 'city', 'state', 'retail_price', 'latitude', 'longitude')
    list_filter = ('state',)
    search_fields = ('name', 'city', 'address', 'opis_id')


@admin.register(USCity)
class USCityAdmin(admin.ModelAdmin):
    list_display = ('city', 'state', 'population', 'latitude', 'longitude')
    list_filter = ('state',)
    search_fields = ('city', 'state')
