import csv
import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from routing.models import FuelStation, USCity


def normalize_city_key(city: str, state: str) -> str:
    """Create a canonical lookup key like 'new york|NY' for fast local city matching."""
    cleaned = city.strip().lower()
    cleaned = re.sub(r'\bsainte\b', 'ste', cleaned)
    cleaned = re.sub(r'\bsaint\b', 'st', cleaned)
    cleaned = re.sub(r'\bst\.\s*', 'st ', cleaned)
    cleaned = re.sub(r'\bmount\b', 'mt', cleaned)
    cleaned = re.sub(r'\bmt\.\s*', 'mt ', cleaned)
    cleaned = re.sub(r'\bfort\b', 'ft', cleaned)
    cleaned = re.sub(r'\bft\.\s*', 'ft ', cleaned)
    cleaned = re.sub(r'[^a-z0-9 ]', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return f'{cleaned}|{state.strip().upper()}'


class Command(BaseCommand):
    help = 'Load pre-geocoded US fuel stations and US cities into the database.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--stations-csv',
            type=str,
            default=str(Path(settings.DATA_DIR) / 'geocoded_stations.csv'),
            help='Path to geocoded_stations.csv',
        )
        parser.add_argument(
            '--cities-csv',
            type=str,
            default=str(Path(settings.DATA_DIR) / 'us_cities.csv'),
            help='Path to us_cities.csv',
        )

    @transaction.atomic
    def handle(self, *args, **options):
        stations_path = Path(options['stations_csv'])
        cities_path = Path(options['cities_csv'])

        if not stations_path.exists():
            self.stderr.write(self.style.ERROR(f'Missing stations CSV: {stations_path}'))
            return
        if not cities_path.exists():
            self.stderr.write(self.style.ERROR(f'Missing cities CSV: {cities_path}'))
            return

        FuelStation.objects.all().delete()
        stations_to_create = []
        with stations_path.open('r', encoding='utf-8', newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                stations_to_create.append(
                    FuelStation(
                        opis_id=int(row['opis_id']),
                        name=row['name'].strip(),
                        address=row['address'].strip(),
                        city=row['city'].strip(),
                        state=row['state'].strip().upper(),
                        rack_id=int(float(row['rack_id'])),
                        retail_price=float(row['retail_price']),
                        latitude=float(row['latitude']),
                        longitude=float(row['longitude']),
                        geocode_source=row.get('geocode_source', 'geonames').strip(),
                    )
                )
        FuelStation.objects.bulk_create(stations_to_create, batch_size=1000)

        USCity.objects.all().delete()
        seen_keys = {}
        with cities_path.open('r', encoding='utf-8', newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                city = row['city'].strip()
                state = row['state'].strip().upper()
                pop = int(float(row['population'])) if row.get('population') else 0
                key = normalize_city_key(city, state)
                existing = seen_keys.get(key)
                if existing is None or pop > existing.population:
                    seen_keys[key] = USCity(
                        city=city,
                        state=state,
                        normalized_key=key,
                        population=pop,
                        latitude=float(row['latitude']),
                        longitude=float(row['longitude']),
                    )
        USCity.objects.bulk_create(list(seen_keys.values()), batch_size=1000)

        self.stdout.write(
            self.style.SUCCESS(
                f'Loaded {len(stations_to_create)} fuel stations and {len(seen_keys)} US cities.'
            )
        )
