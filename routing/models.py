from django.db import models


class FuelStation(models.Model):
    """Represents a US truckstop / fuel station with pre-geocoded coordinates."""

    opis_id = models.IntegerField(unique=True, db_index=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=120)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.IntegerField()
    retail_price = models.FloatField(db_index=True)
    latitude = models.FloatField(db_index=True)
    longitude = models.FloatField(db_index=True)
    geocode_source = models.CharField(max_length=32, default='geonames')

    class Meta:
        ordering = ['retail_price', 'opis_id']
        indexes = [
            models.Index(fields=['state', 'city']),
            models.Index(fields=['latitude', 'longitude']),
        ]

    def __str__(self) -> str:
        return f'{self.name} ({self.city}, {self.state}) - ${self.retail_price:.3f}'


class USCity(models.Model):
    """Pre-loaded US populated places for fast, zero-external-call geocoding."""

    city = models.CharField(max_length=120)
    state = models.CharField(max_length=2, db_index=True)
    normalized_key = models.CharField(max_length=160, unique=True, db_index=True)
    population = models.IntegerField(default=0, db_index=True)
    latitude = models.FloatField()
    longitude = models.FloatField()

    class Meta:
        ordering = ['-population', 'city']
        verbose_name_plural = 'US Cities'

    def __str__(self) -> str:
        return f'{self.city}, {self.state}'
