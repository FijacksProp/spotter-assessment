# Spotter Fuel-Optimized Route Planner API

A high-performance **Django 6.0 + Django REST Framework** API that calculates driving routes between any two locations in the USA, finds the most cost-effective fuel stops along the route (respecting a **500-mile maximum range** and **10 MPG** fuel economy), and returns both an interactive **Leaflet.js map** and **GeoJSON** route data.

---

## Key Architecture & Performance Highlights

1. **Minimal External API Calls (1 call ideal, ≤ 3 worst-case):**
   - **Pre-geocoded Fuel Stations (`6,626` unique US truck stops):** All US stations from `data/fuel-prices-for-be-assessment.csv` were deduplicated by `OPIS Truckstop ID` (taking the lowest retail price per station) and pre-geocoded offline using GeoNames US populated places + Nominatim fallback into `data/geocoded_stations.csv` and SQLite. Canadian stations in the raw CSV are filtered out since routing is restricted to the USA.
   - **Local US City Geocoder (`21,900` US cities):** Standard `"City, ST"` inputs (e.g., `"New York, NY"`, `"Los Angeles, CA"`, `"Chicago, IL"`) resolve locally in `< 1 ms` with **0 external API calls**. Arbitrary street addresses fall back to cached **Nominatim** (`countrycodes=us`) — at most 1 call per unknown endpoint.
   - **Single-Call Routing via OSRM:** Uses the free **OSRM** public routing API (`router.project-osrm.org`) with `overview=full&geometries=geojson` — **1 routing API call per route** (cached in memory for repeat queries and map rendering).

2. **Sub-50ms Spatial Filtering & Fuel Optimization:**
   - **3D Unit-Sphere `cKDTree` (`scipy.spatial`):** All 6,626 fuel stations are indexed in an in-memory KD-tree, filtering corridor stations within 15 miles of a 3,000-mile route polyline in **~2–5 ms**.
   - **Pareto-Pruned Dijkstra Optimizer:** Finds the cost-optimal sequence of fuel stops within the 500-mile tank constraint. A small configurable stop-convenience penalty (`STOP_PENALTY_USD = 3.50`, configurable in `config/settings.py`) avoids impractical 1-gallon micro-stops while keeping coast-to-coast trips near the theoretical global cost minimum in **~30 ms**.
   - **Transparent Fuel Accounting:**
     - Vehicle starts with a full 50-gallon tank (500-mile range) and arrives with 0 gallons remaining after en-route stops.
     - Returns both `en_route_fuel_cost_usd` (sum of fuel pumped at en-route stops) and `total_fuel_cost_usd` (all `total_distance_miles / 10` gallons consumed on the trip).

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
  "include_geojson": true
}
```
Supported location formats: `"City, ST"`, `"City, State"`, full US street addresses, or `"lat,lon"`.

**Response (`200 OK`):**
- `route_summary`: `total_distance_miles`, `estimated_duration_minutes`, `estimated_duration_hours`
- `fuel_summary`: `total_gallons_consumed`, `gallons_purchased_en_route`, `en_route_fuel_cost_usd`, `starting_tank_fuel_cost_usd`, `total_fuel_cost_usd`, `stops_count`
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
