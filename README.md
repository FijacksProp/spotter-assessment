# Spotter Fuel-Optimized Route Planner API

A high-performance **Django 6.1.4 + Django REST Framework** API that calculates driving routes between any two locations in the USA, finds the most cost-effective fuel stops along the route (respecting a **500-mile maximum range** and **10 MPG** fuel economy), and returns both an interactive **Leaflet.js map** and **GeoJSON** route data.

---

## Key Architecture & Performance Highlights

1. **Minimal External API Calls (1 call ideal, ≤ 3 worst-case):**
   - **Pre-geocoded Fuel Stations (`6,626` unique US truck stops):** All US stations from `data/fuel-prices-for-be-assessment.csv` were deduplicated by `OPIS Truckstop ID` (taking the lowest retail price per station) and pre-geocoded offline using GeoNames US populated places + Nominatim fallback into `data/geocoded_stations.csv` and SQLite. Canadian stations in the raw CSV are filtered out since routing is restricted to the USA.
   - **Local US City Geocoder (`21,900` US cities):** Standard `"City, ST"` inputs (e.g., `"New York, NY"`, `"Los Angeles, CA"`, `"Chicago, IL"`) resolve locally in `< 1 ms` with **0 external API calls**. Arbitrary street addresses fall back to cached **Nominatim** (`countrycodes=us`) — at most 1 call per unknown endpoint.
   - **Single-Call Routing via OSRM with Graceful Fallback:** Uses the free **OSRM** public routing API (`router.project-osrm.org`) with `overview=full&geometries=geojson` — **1 routing API call per route** (cached in memory for repeat queries and map rendering). Because OSRM's public demo server can occasionally rate-limit or time out, `osrm_client.py` automatically retries once and falls back to `https://routing.openstreetmap.de/routed-car` (configurable via `OSRM_BASE_URL` and `OSRM_FALLBACK_URL`), returning a clean `503 Service Unavailable` if both are unreachable.

2. **Sub-50ms Spatial Filtering & Fuel Optimization:**
   - **3D Unit-Sphere `cKDTree` (`scipy.spatial`):** All 6,626 fuel stations are indexed in an in-memory KD-tree, filtering corridor stations within 15 miles of a 3,000-mile route polyline in **~2–5 ms**.
   - **Pareto-Pruned Dijkstra Optimizer:** Finds the exact cost-optimal sequence of fuel stops within the 500-mile tank constraint. By default `STOP_PENALTY_USD = 0.0` (pure mathematical cost minimum); you can optionally pass `stop_penalty` in the request (e.g., `3.5` to trade a few dollars for fewer highway stops).
   - **Transparent Fuel Accounting:**
     - Vehicle starts with a full 50-gallon tank (500-mile range) and arrives with 0 gallons remaining after en-route stops.
     - Returns both `en_route_fuel_cost_usd` (actual money pumped at en-route stations) and `total_fuel_cost_usd` (all `total_distance_miles / 10` gallons consumed on the trip).
     - The starting tank's fuel (`starting_tank_fuel_cost_usd`) is priced at `starting_tank_price_per_gallon` from the cheapest station within 25 miles of the origin (`starting_reference_station`, or the route's corridor average if none is within 25 miles), and documented in `fuel_accounting_note`.
   - **Corridor & Detour Simplification:** Each stop records `detour_miles` (perpendicular off-route distance within the 15-mile corridor, up to 30 miles round-trip) for transparency; as a deliberate corridor simplification, `detour_miles` is not charged against the 500-mile tank range or total fuel consumption.

---

## Project Structure

```text
spotter/
├── config/                  # Django project settings & URLs
├── data/
│   ├── fuel-prices-for-be-assessment.csv
│   ├── geocoded_stations.csv
│   └── us_cities.csv
├── routing/
│   ├── management/commands/load_fuel_data.py
│   ├── services/
│   │   ├── geocoder.py      # Local USCity lookup + Nominatim fallback + US bounds validation
│   │   ├── osrm_client.py   # Single-call OSRM client with response caching
│   │   ├── spatial_index.py # In-memory SciPy cKDTree over 6,626 US stations
│   │   ├── optimizer.py     # Pareto-pruned Dijkstra fuel stop optimizer
│   │   ├── map_builder.py   # RDP-simplified GeoJSON FeatureCollection builder
│   │   └── planner.py       # End-to-end orchestration
│   ├── templates/routing/map.html
│   ├── models.py
│   ├── serializers.py
│   ├── views.py
│   ├── urls.py
│   └── tests.py
├── postman_collection.json
├── requirements.txt
└── manage.py
```

---

## Setup & Running Locally

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Apply database migrations
python manage.py migrate

# 3. Load pre-geocoded US fuel stations and US cities
python manage.py load_fuel_data

# 4. Run the development server
python manage.py runserver
```

Run tests:
```bash
python manage.py test
```

---

## API Endpoints

### 1. Plan Fuel-Optimized Route
`POST /api/route/` or `GET /api/route/?start=New York, NY&finish=Los Angeles, CA`

**Request Body (`POST` JSON):**
```json
{
  "start": "New York, NY",
  "finish": "Los Angeles, CA",
  "stop_penalty": 0.0,
  "include_geojson": true
}
```
- `stop_penalty` *(optional, float >= 0, default `0.0`)*: Extra USD weight per stop; `0.0` guarantees the exact global minimum fuel cost, while a small value like `3.5` trades a few dollars for fewer highway stops.
Supported location formats: `"City, ST"`, `"City, State"`, full US street addresses, or `"lat,lon"`.

**Response (`200 OK`):**
- `route_summary`: `total_distance_miles`, `estimated_duration_minutes`, `estimated_duration_hours`
- `fuel_summary`: `total_gallons_consumed`, `gallons_purchased_en_route`, `en_route_fuel_cost_usd`, `starting_tank_gallons_used`, `starting_tank_price_per_gallon`, `starting_tank_fuel_cost_usd`, `starting_reference_station`, `total_fuel_cost_usd`, `stops_count`, `fuel_accounting_note`
- `fuel_stops`: ordered list of optimal stops with `opis_id`, `name`, `address`, `city`, `state`, `mile_marker`, `detour_miles`, `price_per_gallon`, `gallons_purchased`, `cost_usd`
- `map_url`: direct URL to open the interactive **Leaflet.js** route & fuel-stop map in a browser
- `map_geojson`: RFC 7946 GeoJSON `FeatureCollection` (route line + start/finish + numbered fuel stops)
- `meta`: `external_api_calls`, `candidate_stations_evaluated`, `processing_time_ms`

### 2. Interactive Map View
- `GET /api/map/<route_id>/` (renders cached route map with 0 external calls)
- `GET /api/route/map/?start=Chicago, IL&finish=Dallas, TX`

### 3. Health Check
- `GET /api/health/` — confirms loaded station (`6,626`) and US city (`21,900`) counts.

---

## Postman Collection

Import [`postman_collection.json`](./postman_collection.json) into Postman to test cross-country routes, single-tank trips, address geocoding, map rendering, and error validation immediately.
