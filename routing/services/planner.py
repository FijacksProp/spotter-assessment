import hashlib
import time
from typing import Any

from django.conf import settings
from django.core.cache import cache

from routing.services.geocoder import LocationValidationError, ResolvedLocation, resolve_us_location
from routing.services.map_builder import build_route_geojson
from routing.services.optimizer import NoFeasibleFuelPlanError, optimize_fuel_stops
from routing.services.osrm_client import fetch_driving_route
from routing.services.spatial_index import station_index


def _serialize_station(station) -> dict | None:
    if station is None:
        return None
    return {
        'opis_id': station.opis_id,
        'name': station.name,
        'address': station.address,
        'city': station.city,
        'state': station.state,
        'latitude': station.latitude,
        'longitude': station.longitude,
        'retail_price': round(station.retail_price, 4),
    }


def plan_fuel_optimized_route(
    start_input: Any,
    finish_input: Any,
    stop_penalty: float | None = None,
) -> dict:
    """End-to-end orchestration: resolve locations, fetch route, optimize stops, and cache map."""
    t_start = time.perf_counter()

    start_loc: ResolvedLocation = resolve_us_location(start_input)
    finish_loc: ResolvedLocation = resolve_us_location(finish_input)

    if (
        abs(start_loc.latitude - finish_loc.latitude) < 1e-4
        and abs(start_loc.longitude - finish_loc.longitude) < 1e-4
    ):
        raise LocationValidationError('Start and finish locations must be different.')

    route = fetch_driving_route(
        start_lat=start_loc.latitude,
        start_lon=start_loc.longitude,
        finish_lat=finish_loc.latitude,
        finish_lon=finish_loc.longitude,
    )

    cfg = settings.FUEL_ROUTING
    corridor_miles = cfg['CORRIDOR_RADIUS_MILES']
    max_corridor = cfg['MAX_CORRIDOR_RADIUS_MILES']
    max_range = cfg['MAX_RANGE_MILES']
    mpg = cfg['VEHICLE_MPG']
    effective_stop_penalty = float(
        stop_penalty if stop_penalty is not None else cfg.get('STOP_PENALTY_USD', 0.0)
    )

    candidates = station_index.find_stations_along_route(
        route_coords=route.coordinates,
        total_route_miles=route.distance_miles,
        corridor_miles=corridor_miles,
    )
    starting_ref = station_index.find_cheapest_near_point(
        lat=start_loc.latitude,
        lon=start_loc.longitude,
        radius_miles=25.0,
    )

    try:
        optimization = optimize_fuel_stops(
            candidates=candidates,
            total_distance_miles=route.distance_miles,
            starting_ref_station=starting_ref,
            corridor_miles_used=corridor_miles,
            max_range_miles=max_range,
            mpg=mpg,
            stop_penalty_usd=effective_stop_penalty,
        )
    except NoFeasibleFuelPlanError:
        corridor_miles = max_corridor
        candidates = station_index.find_stations_along_route(
            route_coords=route.coordinates,
            total_route_miles=route.distance_miles,
            corridor_miles=corridor_miles,
        )
        optimization = optimize_fuel_stops(
            candidates=candidates,
            total_distance_miles=route.distance_miles,
            starting_ref_station=starting_ref,
            corridor_miles_used=corridor_miles,
            max_range_miles=max_range,
            mpg=mpg,
            stop_penalty_usd=effective_stop_penalty,
        )

    geojson = build_route_geojson(
        start=start_loc,
        finish=finish_loc,
        route_coords=route.coordinates,
        duration_minutes=route.duration_minutes,
        optimization=optimization,
    )

    route_id = hashlib.sha256(
        f'{start_loc.latitude:.4f},{start_loc.longitude:.4f}->{finish_loc.latitude:.4f},{finish_loc.longitude:.4f}:p={effective_stop_penalty:.2f}'.encode('utf-8')
    ).hexdigest()[:16]

    elapsed_ms = round((time.perf_counter() - t_start) * 1000, 2)
    external_calls = start_loc.external_calls + finish_loc.external_calls + route.external_calls

    result = {
        'route_id': route_id,
        'start': {
            'query': start_loc.query,
            'display_name': start_loc.display_name,
            'latitude': start_loc.latitude,
            'longitude': start_loc.longitude,
            'geocode_source': start_loc.source,
        },
        'finish': {
            'query': finish_loc.query,
            'display_name': finish_loc.display_name,
            'latitude': finish_loc.latitude,
            'longitude': finish_loc.longitude,
            'geocode_source': finish_loc.source,
        },
        'route_summary': {
            'total_distance_miles': optimization.total_distance_miles,
            'estimated_duration_minutes': round(route.duration_minutes, 1),
            'estimated_duration_hours': round(route.duration_minutes / 60.0, 2),
        },
        'fuel_summary': {
            'vehicle_max_range_miles': optimization.max_range_miles,
            'vehicle_mpg': optimization.vehicle_mpg,
            'tank_capacity_gallons': optimization.tank_capacity_gallons,
            'total_gallons_consumed': optimization.total_gallons_consumed,
            'gallons_purchased_en_route': optimization.gallons_purchased_en_route,
            'starting_tank_gallons_used': optimization.starting_tank_gallons_used,
            'en_route_fuel_cost_usd': optimization.en_route_fuel_cost_usd,
            'starting_tank_fuel_cost_usd': optimization.starting_tank_fuel_cost_usd,
            'starting_tank_price_per_gallon': (
                round(optimization.starting_reference_station.retail_price, 4)
                if optimization.starting_reference_station
                else None
            ),
            'total_fuel_cost_usd': optimization.total_fuel_cost_usd,
            'starting_reference_station': _serialize_station(optimization.starting_reference_station),
            'fuel_accounting_note': (
                'Vehicle starts with a full 50-gallon (500-mile) tank. Starting tank fuel consumed '
                'is priced at the cheapest station within 25 miles of the origin '
                '(starting_reference_station); en_route_fuel_cost_usd reflects only fuel pumped '
                'at en-route stops.'
            ),
            'stops_count': len(optimization.fuel_stops),
        },
        'fuel_stops': [
            {
                'stop_number': s.stop_number,
                'opis_id': s.opis_id,
                'name': s.name,
                'address': s.address,
                'city': s.city,
                'state': s.state,
                'latitude': s.latitude,
                'longitude': s.longitude,
                'mile_marker': s.mile_marker,
                'detour_miles': s.detour_miles,
                'price_per_gallon': s.price_per_gallon,
                'gallons_purchased': s.gallons_purchased,
                'cost_usd': s.cost_usd,
                'fuel_on_arrival_gallons': s.fuel_on_arrival_gallons,
                'fuel_after_fill_gallons': s.fuel_after_fill_gallons,
            }
            for s in optimization.fuel_stops
        ],
        'map_geojson': geojson,
        'meta': {
            'external_api_calls': external_calls,
            'stop_penalty_usd': round(effective_stop_penalty, 2),
            'corridor_radius_miles': optimization.corridor_miles_used,
            'candidate_stations_evaluated': optimization.candidate_stations_considered,
            'processing_time_ms': elapsed_ms,
        },
    }

    cache.set(f'route_map:{route_id}', result, timeout=60 * 60 * 6)
    return result
