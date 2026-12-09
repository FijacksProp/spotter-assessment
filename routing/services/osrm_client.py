from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache


_SESSION = requests.Session()
_SESSION.headers.update({'User-Agent': 'SpotterFuelRouter/1.0'})


class RoutingServiceError(Exception):
    """Raised when the external routing API fails or cannot find a driving route."""


@dataclass(frozen=True)
class RouteResult:
    distance_miles: float
    duration_minutes: float
    coordinates: list[tuple[float, float]]  # (lon, lat) pairs
    external_calls: int = 0


def fetch_driving_route(
    start_lat: float,
    start_lon: float,
    finish_lat: float,
    finish_lon: float,
) -> RouteResult:
    """Fetch a driving route from OSRM in a single HTTP request (with response caching)."""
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

    base_url = settings.FUEL_ROUTING['OSRM_BASE_URL'].rstrip('/')
    timeout = settings.FUEL_ROUTING['REQUEST_TIMEOUT_SECONDS']
    url = f'{base_url}/route/v1/driving/{start_lon},{start_lat};{finish_lon},{finish_lat}'

    try:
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
        payload = resp.json()
    except requests.RequestException as exc:
        raise RoutingServiceError(f'Routing API request failed: {exc}') from exc

    if payload.get('code') != 'Ok' or not payload.get('routes'):
        message = payload.get('message') or payload.get('code') or 'No route found'
        raise RoutingServiceError(f'Could not compute driving route: {message}')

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
        external_calls=1,
    )
