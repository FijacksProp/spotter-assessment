import math

from routing.services.geocoder import ResolvedLocation
from routing.services.optimizer import OptimizationResult


def _perp_distance_sq(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> float:
    dx = bx - ax
    dy = by - ay
    if dx == 0.0 and dy == 0.0:
        return (px - ax) ** 2 + (py - ay) ** 2
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return (px - proj_x) ** 2 + (py - proj_y) ** 2


def simplify_polyline(
    coords: list[tuple[float, float]],
    tolerance: float = 0.002,
    max_points: int = 500,
) -> list[list[float]]:
    """Iterative Ramer-Douglas-Peucker simplification to keep GeoJSON compact and fast."""
    if len(coords) <= 2:
        return [[round(lon, 5), round(lat, 5)] for lon, lat in coords]

    # Pre-downsample very large polylines (e.g. 35k+ points) so RDP runs in <10ms
    if len(coords) > 2500:
        stride = len(coords) // 2500
        coords = coords[::stride] + ([coords[-1]] if (len(coords) - 1) % stride != 0 else [])

    def _run_rdp(tol: float) -> list[tuple[float, float]]:
        tol_sq = tol * tol
        keep = [False] * len(coords)
        keep[0] = True
        keep[-1] = True
        stack = [(0, len(coords) - 1)]
        while stack:
            start_i, end_i = stack.pop()
            if end_i - start_i <= 1:
                continue
            ax, ay = coords[start_i]
            bx, by = coords[end_i]
            max_d_sq = -1.0
            max_idx = -1
            for i in range(start_i + 1, end_i):
                d_sq = _perp_distance_sq(coords[i][0], coords[i][1], ax, ay, bx, by)
                if d_sq > max_d_sq:
                    max_d_sq = d_sq
                    max_idx = i
            if max_d_sq > tol_sq and max_idx != -1:
                keep[max_idx] = True
                stack.append((start_i, max_idx))
                stack.append((max_idx, end_i))
        return [pt for pt, k in zip(coords, keep) if k]

    simplified = _run_rdp(tolerance)
    if len(simplified) > max_points:
        step = math.ceil(len(simplified) / max_points)
        simplified = simplified[::step]
        if simplified[-1] != coords[-1]:
            simplified.append(coords[-1])

    return [[round(lon, 5), round(lat, 5)] for lon, lat in simplified]


def build_route_geojson(
    start: ResolvedLocation,
    finish: ResolvedLocation,
    route_coords: list[tuple[float, float]],
    duration_minutes: float,
    optimization: OptimizationResult,
) -> dict:
    """Build a GeoJSON FeatureCollection representing the route, endpoints, and fuel stops."""
    simplified_coords = simplify_polyline(route_coords)

    features = [
        {
            'type': 'Feature',
            'properties': {
                'feature_type': 'route',
                'distance_miles': optimization.total_distance_miles,
                'duration_minutes': round(duration_minutes, 1),
                'total_fuel_cost_usd': optimization.total_fuel_cost_usd,
                'stroke': '#2563eb',
                'stroke-width': 4,
            },
            'geometry': {
                'type': 'LineString',
                'coordinates': simplified_coords,
            },
        },
        {
            'type': 'Feature',
            'properties': {
                'feature_type': 'start',
                'label': 'Start',
                'name': start.display_name,
                'marker-color': '#16a34a',
                'marker-symbol': 'car',
            },
            'geometry': {
                'type': 'Point',
                'coordinates': [round(start.longitude, 5), round(start.latitude, 5)],
            },
        },
        {
            'type': 'Feature',
            'properties': {
                'feature_type': 'finish',
                'label': 'Finish',
                'name': finish.display_name,
                'marker-color': '#dc2626',
                'marker-symbol': 'flag',
            },
            'geometry': {
                'type': 'Point',
                'coordinates': [round(finish.longitude, 5), round(finish.latitude, 5)],
            },
        },
    ]

    for stop in optimization.fuel_stops:
        features.append(
            {
                'type': 'Feature',
                'properties': {
                    'feature_type': 'fuel_stop',
                    'stop_number': stop.stop_number,
                    'opis_id': stop.opis_id,
                    'name': stop.name,
                    'address': stop.address,
                    'city': stop.city,
                    'state': stop.state,
                    'mile_marker': stop.mile_marker,
                    'price_per_gallon': stop.price_per_gallon,
                    'gallons_purchased': stop.gallons_purchased,
                    'cost_usd': stop.cost_usd,
                    'marker-color': '#f59e0b',
                    'marker-symbol': 'fuel',
                },
                'geometry': {
                    'type': 'Point',
                    'coordinates': [round(stop.longitude, 5), round(stop.latitude, 5)],
                },
            }
        )

    return {
        'type': 'FeatureCollection',
        'features': features,
    }
