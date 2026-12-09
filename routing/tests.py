from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from routing.management.commands.load_fuel_data import normalize_city_key
from routing.models import FuelStation, USCity
from routing.services.geocoder import LocationValidationError, resolve_us_location
from routing.services.optimizer import NoFeasibleFuelPlanError, optimize_fuel_stops
from routing.services.osrm_client import RouteResult
from routing.services.spatial_index import CandidateStation, station_index


class OptimizerUnitTests(TestCase):
    def _station(self, opis_id: int, mile: float, price: float) -> CandidateStation:
        return CandidateStation(
            opis_id=opis_id,
            name=f'Station {opis_id}',
            address='I-80',
            city='Town',
            state='IA',
            retail_price=price,
            latitude=41.5,
            longitude=-93.5 + mile * 0.01,
            mile_marker=mile,
            detour_miles=1.0,
        )

    def test_short_trip_requires_zero_en_route_stops(self):
        ref = self._station(1, 0.0, 3.00)
        res = optimize_fuel_stops(
            candidates=[ref],
            total_distance_miles=250.0,
            starting_ref_station=ref,
            corridor_miles_used=15.0,
        )
        self.assertEqual(res.fuel_stops, [])
        self.assertEqual(res.total_gallons_consumed, 25.0)
        self.assertEqual(res.total_fuel_cost_usd, 75.0)

    def test_lookahead_buys_minimum_to_reach_cheaper_station(self):
        # 800-mile trip:
        # Start full (500 mi). First stop at mile 300 ($4.00/gal), cheaper station at mile 450 ($2.50/gal).
        # Optimal plan skips mile 300 completely (since 500 mi tank reaches mile 450!),
        # stops at mile 450 with 5 gal left, and buys 30 gal @ $2.50 = $75.00 to finish at 800.
        s1 = self._station(1, 300.0, 4.00)
        s2 = self._station(2, 450.0, 2.50)
        ref = self._station(0, 0.0, 3.00)
        res = optimize_fuel_stops(
            candidates=[s1, s2],
            total_distance_miles=800.0,
            starting_ref_station=ref,
            corridor_miles_used=15.0,
        )
        self.assertEqual(len(res.fuel_stops), 1)
        self.assertEqual(res.fuel_stops[0].opis_id, 2)
        self.assertEqual(res.fuel_stops[0].gallons_purchased, 30.0)
        self.assertEqual(res.en_route_fuel_cost_usd, 75.0)
        self.assertEqual(res.total_gallons_consumed, 80.0)

    def test_fills_full_at_cheap_station_before_expensive_stretch(self):
        # 1050-mile trip:
        # s1 at mile 400 ($2.50), s2 at mile 850 ($4.00) -> fills to 500 at s1 (buys 40 gal = $100),
        # arrives at s2 with 50 mi (5 gal) left, needs 200 mi (20 gal) to reach 1050, buys 15 gal @ $4.00 = $60.
        # Total en-route = 55 gal, $160.00.
        s1 = self._station(1, 400.0, 2.50)
        s2 = self._station(2, 850.0, 4.00)
        ref = self._station(0, 0.0, 3.00)
        res = optimize_fuel_stops(
            candidates=[s1, s2],
            total_distance_miles=1050.0,
            starting_ref_station=ref,
            corridor_miles_used=15.0,
        )
        self.assertEqual(len(res.fuel_stops), 2)
        self.assertEqual(res.fuel_stops[0].gallons_purchased, 40.0)
        self.assertEqual(res.fuel_stops[1].gallons_purchased, 15.0)
        self.assertEqual(res.en_route_fuel_cost_usd, 160.0)

    def test_gap_over_500_miles_raises_error(self):
        s1 = self._station(1, 100.0, 3.00)
        s2 = self._station(2, 700.0, 3.00)
        with self.assertRaises(NoFeasibleFuelPlanError):
            optimize_fuel_stops(
                candidates=[s1, s2],
                total_distance_miles=1000.0,
                starting_ref_station=s1,
                corridor_miles_used=15.0,
            )


class GeocoderAndAPITests(TestCase):
    def setUp(self):
        cache.clear()
        USCity.objects.create(
            city='New York',
            state='NY',
            normalized_key=normalize_city_key('New York', 'NY'),
            population=8804190,
            latitude=40.71427,
            longitude=-74.00597,
        )
        USCity.objects.create(
            city='Chicago',
            state='IL',
            normalized_key=normalize_city_key('Chicago', 'IL'),
            population=2746388,
            latitude=41.85003,
            longitude=-87.65005,
        )
        FuelStation.objects.create(
            opis_id=1001,
            name='Start Stop',
            address='I-95 EXIT 1',
            city='Newark',
            state='NJ',
            rack_id=100,
            retail_price=3.20,
            latitude=40.7357,
            longitude=-74.1724,
        )
        FuelStation.objects.create(
            opis_id=1002,
            name='Midway Cheap Fuel',
            address='I-80 EXIT 200',
            city='Hubbard',
            state='OH',
            rack_id=101,
            retail_price=2.95,
            latitude=41.1570,
            longitude=-80.5690,
        )
        FuelStation.objects.create(
            opis_id=1003,
            name='Late Expensive Fuel',
            address='I-80 EXIT 10',
            city='Gary',
            state='IN',
            rack_id=102,
            retail_price=3.85,
            latitude=41.5934,
            longitude=-87.3464,
        )
        station_index.reset()
        self.client = APIClient()

    def tearDown(self):
        station_index.reset()

    def test_local_city_lookup_makes_zero_external_calls(self):
        loc = resolve_us_location('New York, NY')
        self.assertEqual(loc.external_calls, 0)
        self.assertEqual(loc.source, 'local_city_db')

    def test_non_us_coordinates_rejected(self):
        with self.assertRaises(LocationValidationError):
            resolve_us_location('51.5074, -0.1278')

    def test_health_endpoint(self):
        resp = self.client.get('/api/health/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['fuel_stations_loaded'], 3)
        self.assertEqual(resp.json()['us_cities_loaded'], 2)

    @patch('routing.services.planner.fetch_driving_route')
    def test_route_endpoint_and_map_view(self, mock_route):
        # Mock ~790 mile NYC -> Chicago route passing through Newark, Hubbard OH, Gary IN
        mock_route.return_value = RouteResult(
            distance_miles=790.0,
            duration_minutes=720.0,
            coordinates=[
                (-74.00597, 40.71427),
                (-74.1724, 40.7357),
                (-77.5, 41.0),
                (-80.5690, 41.1570),
                (-84.0, 41.4),
                (-87.3464, 41.5934),
                (-87.65005, 41.85003),
            ],
            external_calls=1,
        )

        resp = self.client.post(
            '/api/route/',
            {'start': 'New York, NY', 'finish': 'Chicago, IL'},
            format='json',
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()

        self.assertEqual(data['meta']['external_api_calls'], 1)
        self.assertEqual(data['route_summary']['total_distance_miles'], 790.0)
        self.assertEqual(data['fuel_summary']['total_gallons_consumed'], 79.0)
        self.assertGreaterEqual(len(data['fuel_stops']), 1)
        self.assertEqual(data['fuel_stops'][0]['opis_id'], 1002)
        self.assertIn('map_geojson', data)
        self.assertIn('map_url', data)

        # Verify interactive map endpoint renders with 0 extra API calls
        map_resp = self.client.get(f"/api/map/{data['route_id']}/")
        self.assertEqual(map_resp.status_code, 200)
        self.assertContains(map_resp, 'Midway Cheap Fuel')

    def test_invalid_payload_returns_400(self):
        resp = self.client.post('/api/route/', {'start': ''}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_non_us_origin_returns_400(self):
        resp = self.client.post(
            '/api/route/',
            {'start': '51.5074, -0.1278', 'finish': 'New York, NY'},
            format='json',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('outside the United States', resp.json()['error'])

    @patch('routing.services.planner.fetch_driving_route')
    def test_trip_under_500_miles_returns_zero_stops(self, mock_route):
        mock_route.return_value = RouteResult(
            distance_miles=240.0,
            duration_minutes=220.0,
            coordinates=[
                (-74.00597, 40.71427),
                (-74.1724, 40.7357),
                (-76.5, 41.0),
            ],
            external_calls=1,
        )
        resp = self.client.post(
            '/api/route/',
            {'start': 'New York, NY', 'finish': '41.0, -76.5'},
            format='json',
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['fuel_stops'], [])
        self.assertEqual(data['fuel_summary']['stops_count'], 0)
        self.assertEqual(data['fuel_summary']['total_gallons_consumed'], 24.0)
        self.assertEqual(data['fuel_summary']['total_fuel_cost_usd'], round(24.0 * 3.20, 2))

    @patch('routing.services.planner.fetch_driving_route')
    def test_coast_to_coast_every_gap_under_500_miles_and_weighted_cost(self, mock_route):
        # Create a 2,800-mile synthetic coast-to-coast route with stations spaced every ~200 miles
        FuelStation.objects.all().delete()
        coords = []
        prices = [3.25, 3.10, 2.95, 3.05, 2.80, 2.90, 3.15, 3.30, 3.20, 2.99, 3.12, 3.40, 3.35]
        for idx, price in enumerate(prices):
            lon = -74.0 - idx * 3.4
            lat = 40.7 - idx * 0.5
            coords.append((lon, lat))
            FuelStation.objects.create(
                opis_id=2000 + idx,
                name=f'Coast Stop {idx}',
                address=f'I-80 EXIT {idx}',
                city=f'City{idx}',
                state='IA',
                rack_id=500,
                retail_price=price,
                latitude=lat,
                longitude=lon,
            )
        coords.append((-118.24368, 34.05223))
        station_index.reset()

        total_miles = 2800.0
        mock_route.return_value = RouteResult(
            distance_miles=total_miles,
            duration_minutes=2500.0,
            coordinates=coords,
            external_calls=1,
        )

        resp = self.client.post(
            '/api/route/',
            {'start': '40.7, -74.0', 'finish': '34.05223, -118.24368'},
            format='json',
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        stops = data['fuel_stops']
        self.assertGreaterEqual(len(stops), 5)

        # Verify every gap (start -> stop 1, stop i -> stop i+1, last stop -> finish) <= 500 miles
        prev_mile = 0.0
        for stop in stops:
            gap = stop['mile_marker'] - prev_mile
            self.assertLessEqual(gap, 500.001)
            prev_mile = stop['mile_marker']
        self.assertLessEqual(total_miles - prev_mile, 500.001)

        # Verify total fuel cost == (miles / 10) * weighted average price
        fs = data['fuel_summary']
        expected_gallons = total_miles / 10.0
        self.assertAlmostEqual(fs['total_gallons_consumed'], expected_gallons, places=2)

        weighted_numerator = sum(s['gallons_purchased'] * s['price_per_gallon'] for s in stops)
        weighted_numerator += fs['starting_tank_gallons_used'] * fs['starting_tank_price_per_gallon']
        weighted_price = weighted_numerator / expected_gallons
        self.assertAlmostEqual(fs['total_fuel_cost_usd'], round(expected_gallons * weighted_price, 2), delta=0.02)

    @patch('routing.services.osrm_client._SESSION.get')
    def test_osrm_fallback_when_primary_fails(self, mock_get):
        import requests as req_lib

        class FakeResp:
            def raise_for_status(self):
                return None

            def json(self):
                return {
                    'code': 'Ok',
                    'routes': [
                        {
                            'distance': 160934.4,
                            'duration': 5400.0,
                            'geometry': {
                                'coordinates': [[-74.00597, 40.71427], [-75.16522, 39.95258]]
                            },
                        }
                    ],
                }

        # Primary fails twice (initial + 1 retry), fallback succeeds on 3rd call
        mock_get.side_effect = [
            req_lib.Timeout('primary timeout'),
            req_lib.Timeout('primary retry timeout'),
            FakeResp(),
        ]
        resp = self.client.post(
            '/api/route/',
            {'start': 'New York, NY', 'finish': '39.95258, -75.16522'},
            format='json',
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mock_get.call_count, 3)
