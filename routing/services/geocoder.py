import hashlib
import re
from dataclasses import dataclass
from typing import Any

import requests
from django.conf import settings
from django.core.cache import cache

from routing.management.commands.load_fuel_data import normalize_city_key
from routing.models import USCity


US_STATE_NAME_TO_ABBR = {
    'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR',
    'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE',
    'district of columbia': 'DC', 'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI',
    'idaho': 'ID', 'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA',
    'kansas': 'KS', 'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME',
    'maryland': 'MD', 'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN',
    'mississippi': 'MS', 'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE',
    'nevada': 'NV', 'new hampshire': 'NH', 'new jersey': 'NJ', 'new mexico': 'NM',
    'new york': 'NY', 'north carolina': 'NC', 'north dakota': 'ND', 'ohio': 'OH',
    'oklahoma': 'OK', 'oregon': 'OR', 'pennsylvania': 'PA', 'rhode island': 'RI',
    'south carolina': 'SC', 'south dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX',
    'utah': 'UT', 'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA',
    'west virginia': 'WV', 'wisconsin': 'WI', 'wyoming': 'WY',
}

COMMON_CITY_ALIASES = {
    'nyc': ('new york city', 'NY'),
    'new york': ('new york city', 'NY'),
    'new york city': ('new york city', 'NY'),
    'la': ('los angeles', 'CA'),
    'sf': ('san francisco', 'CA'),
    'dc': ('washington', 'DC'),
    'washington dc': ('washington', 'DC'),
    'washington d c': ('washington', 'DC'),
    'vegas': ('las vegas', 'NV'),
    'philly': ('philadelphia', 'PA'),
    'chi': ('chicago', 'IL'),
    'nola': ('new orleans', 'LA'),
    'atl': ('atlanta', 'GA'),
    'dfw': ('dallas', 'TX'),
}


class LocationValidationError(Exception):
    """Raised when a start/finish location cannot be resolved within the USA."""


@dataclass(frozen=True)
class ResolvedLocation:
    query: str
    display_name: str
    latitude: float
    longitude: float
    source: str
    external_calls: int = 0


def is_within_usa(lat: float, lon: float) -> bool:
    """Validate coordinates fall within US bounds (contiguous US, Alaska, or Hawaii)."""
    contiguous = 24.3 <= lat <= 49.5 and -125.0 <= lon <= -66.5
    alaska = 51.0 <= lat <= 71.6 and -179.9 <= lon <= -129.9
    hawaii = 18.8 <= lat <= 22.4 and -160.5 <= lon <= -154.7
    return contiguous or alaska or hawaii


def _parse_direct_coordinates(raw: Any) -> tuple[float, float] | None:
    if isinstance(raw, dict):
        lat = raw.get('lat', raw.get('latitude'))
        lon = raw.get('lon', raw.get('lng', raw.get('longitude')))
        if lat is not None and lon is not None:
            return float(lat), float(lon)
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        return float(raw[0]), float(raw[1])
    if isinstance(raw, str):
        m = re.match(r'^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$', raw)
        if m:
            return float(m.group(1)), float(m.group(2))
    return None


def _try_local_city_lookup(query: str) -> USCity | None:
    cleaned = re.sub(r',?\s*(usa|united states|u\.s\.a\.|u\.s\.|us)\s*$', '', query.strip(), flags=re.I)
    alias_key = re.sub(r'[^a-z0-9 ]', ' ', cleaned.lower())
    alias_key = re.sub(r'\s+', ' ', alias_key).strip()
    if alias_key in COMMON_CITY_ALIASES:
        city_name, state_abbr = COMMON_CITY_ALIASES[alias_key]
        return USCity.objects.filter(normalized_key=normalize_city_key(city_name, state_abbr)).first()

    # Pattern 1: "City, ST" or "City, State Name"
    if ',' in cleaned:
        parts = [p.strip() for p in cleaned.split(',') if p.strip()]
        if len(parts) == 2:
            city_part, state_part = parts
            state_abbr = state_part.upper() if len(state_part) == 2 else US_STATE_NAME_TO_ABBR.get(state_part.lower())
            if state_abbr:
                hit = USCity.objects.filter(normalized_key=normalize_city_key(city_part, state_abbr)).first()
                if hit is None:
                    hit = USCity.objects.filter(
                        normalized_key=normalize_city_key(f'{city_part} city', state_abbr)
                    ).first()
                if hit:
                    return hit

    # Pattern 2: "City ST" without comma (e.g., "Chicago IL")
    m = re.match(r'^(.+?)\s+([A-Za-z]{2})$', cleaned)
    if m:
        city_part, state_abbr = m.group(1), m.group(2).upper()
        if state_abbr in set(US_STATE_NAME_TO_ABBR.values()):
            hit = USCity.objects.filter(normalized_key=normalize_city_key(city_part, state_abbr)).first()
            if hit:
                return hit

    # Pattern 3: City name alone (e.g., "Chicago", "Miami", "Seattle") -> match highest-population US city
    # Only match exact city string if unambiguous or major city (pop >= 25,000) to avoid shadowing street addresses
    if ',' not in cleaned and not any(ch.isdigit() for ch in cleaned):
        norm_prefix = normalize_city_key(cleaned, '').split('|')[0]
        if norm_prefix:
            hit = (
                USCity.objects.filter(normalized_key__startswith=f'{norm_prefix}|', population__gte=25000)
                .order_by('-population')
                .first()
            )
            if hit:
                return hit

    return None


def resolve_us_location(raw_location: Any) -> ResolvedLocation:
    """Resolve a US location string or coordinate pair to (lat, lon).

    Checks direct coordinates and local USCity database first (0 external API calls),
    then falls back to cached Nominatim US geocoding (at most 1 external call).
    """
    coords = _parse_direct_coordinates(raw_location)
    if coords is not None:
        lat, lon = coords
        if not is_within_usa(lat, lon):
            raise LocationValidationError(
                f'Coordinates ({lat}, {lon}) are outside the United States.'
            )
        return ResolvedLocation(
            query=str(raw_location),
            display_name=f'{lat:.5f}, {lon:.5f}',
            latitude=lat,
            longitude=lon,
            source='coordinates',
            external_calls=0,
        )

    if not isinstance(raw_location, str) or not raw_location.strip():
        raise LocationValidationError('Location must be a non-empty US city/address string or coordinates.')

    query = raw_location.strip()
    local_city = _try_local_city_lookup(query)
    if local_city is not None:
        return ResolvedLocation(
            query=query,
            display_name=f'{local_city.city}, {local_city.state}, USA',
            latitude=local_city.latitude,
            longitude=local_city.longitude,
            source='local_city_db',
            external_calls=0,
        )

    cache_key = f'geocode:us:{hashlib.sha256(query.lower().encode("utf-8")).hexdigest()[:24]}'
    cached = cache.get(cache_key)
    if cached is not None:
        return ResolvedLocation(
            query=query,
            display_name=cached['display_name'],
            latitude=cached['latitude'],
            longitude=cached['longitude'],
            source='geocode_cache',
            external_calls=0,
        )

    nominatim_url = f"{settings.FUEL_ROUTING['NOMINATIM_BASE_URL'].rstrip('/')}/search"
    timeout = settings.FUEL_ROUTING['REQUEST_TIMEOUT_SECONDS']
    try:
        resp = requests.get(
            nominatim_url,
            params={
                'q': query,
                'format': 'jsonv2',
                'addressdetails': 1,
                'countrycodes': 'us',
                'limit': 1,
            },
            headers={'User-Agent': 'SpotterFuelRouter/1.0'},
            timeout=timeout,
        )
        resp.raise_for_status()
        results = resp.json()
    except requests.RequestException as exc:
        raise LocationValidationError(f'Geocoding service failed for "{query}": {exc}') from exc

    if not results:
        raise LocationValidationError(
            f'Could not find location "{query}" within the United States.'
        )

    top = results[0]
    lat = float(top['lat'])
    lon = float(top['lon'])
    country_code = (top.get('address') or {}).get('country_code', 'us').lower()
    if country_code != 'us' or not is_within_usa(lat, lon):
        raise LocationValidationError(f'Location "{query}" is outside the United States.')

    display_name = top.get('display_name', query)
    cache.set(
        cache_key,
        {'display_name': display_name, 'latitude': lat, 'longitude': lon},
        timeout=60 * 60 * 24,
    )
    return ResolvedLocation(
        query=query,
        display_name=display_name,
        latitude=lat,
        longitude=lon,
        source='nominatim',
        external_calls=1,
    )
