import time
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache


_SESSION = requests.Session()
_SESSION.headers.update({'User-Agent': 'SpotterFuelRouter/1.0'})


class RoutingServiceError(Exception):
    """Raised when external routing APIs fail, rate-limit, or cannot find a driving route."""


@dataclass(frozen=True)
class RouteResult:
    distance_miles: float
    duration_minutes: float
    coordinates: list[tuple[float, float]]  # (lon, lat) pairs
    external_calls: int = 0


def _query_osrm_endpoint(
    base_url: str,
    start_lat: float,
    start_lon: float,
    finish_lat: float,
    finish_lon: float,
    timeout: float,
) -> dict:
    url = f"{base_url.rstrip('/')}/route/v1/driving/{start_lon},{start_lat};{finish_lon},{finish_lat}"
    resp = _SESSION.get(
        url,
        params={
            'overview': 'full',
            'geometries': 'geojson',
            'steps': 'false',
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def fetch_driving_route(
    start_lat: float,
    start_lon: float,
    finish_lat: float,
    finish_lon: float,
) -> RouteResult:
    """Fetch a driving route from OSRM in a single HTTP request with retry & fallback."""
    cache_key = (
        f'osrm:route:{start_lat:.4f},{start_lon:.4f}:{finish_lat:.4f},{finish_lon:.4f}'
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return RouteResult(
            distance_miles=cached['distance_miles'],
            duration_minutes=cached['duration_minutes'],
            coordinates=cached['coordinates'],
            external_calls=0,
        )

    primary_url = settings.FUEL_ROUTING['OSRM_BASE_URL']
    fallback_url = settings.FUEL_ROUTING.get('OSRM_FALLBACK_URL', '')
    timeout = settings.FUEL_ROUTING['REQUEST_TIMEOUT_SECONDS']

    endpoints = [primary_url]
    if fallback_url and fallback_url.rstrip('/') != primary_url.rstrip('/'):
        endpoints.append(fallback_url)

    payload = None
    last_error: Exception | None = None
    calls_made = 0

    for idx, base_url in enumerate(endpoints):
        attempts = 2 if idx == 0 else 1
        for attempt in range(attempts):
            calls_made += 1
            try:
                payload = _query_osrm_endpoint(
                    base_url, start_lat, start_lon, finish_lat, finish_lon, timeout
                )
                if payload.get('code') == 'Ok' and payload.get('routes'):
                    break
                # Non-Ok logical response (e.g. NoRoute) should not blindly retry unless server error
                message = payload.get('message') or payload.get('code') or 'No route found'
                raise RoutingServiceError(f'Could not compute driving route: {message}')
            except requests.RequestException as exc:
                last_error = exc
                payload = None
                if attempt + 1 < attempts:
                    time.sleep(0.5)
        if payload is not None and payload.get('code') == 'Ok' and payload.get('routes'):
            break

    if payload is None:
        raise RoutingServiceError(
            'Routing service is temporarily unavailable or rate-limited. '
            'Please retry shortly or configure OSRM_BASE_URL. '
            f'Details: {last_error}'
        ) from last_error

    route = payload['routes'][0]
    distance_miles = route['distance'] / 1609.344
    duration_minutes = route['duration'] / 60.0
    raw_coords = route['geometry']['coordinates']
    coordinates = [(float(lon), float(lat)) for lon, lat in raw_coords]

    cache.set(
        cache_key,
        {
            'distance_miles': distance_miles,
            'duration_minutes': duration_minutes,
            'coordinates': coordinates,
        },
        timeout=60 * 60 * 6,
    )
    return RouteResult(
        distance_miles=distance_miles,
        duration_minutes=duration_minutes,
        coordinates=coordinates,
        external_calls=calls_made,
    )
