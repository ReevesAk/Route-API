from unittest.mock import patch

import requests
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from fuel.optimizer import FuelPlan, InfeasibleRouteError

MOCK_GEOJSON = {
    'type': 'FeatureCollection',
    'features': [{
        'type'    : 'Feature',
        'geometry': {
            'type'       : 'LineString',
            'coordinates': [
                [-74.0060, 40.7128],   # NYC
                [-87.6298, 41.8781],   # Chicago
                [-118.2437, 34.0522],  # LA
            ],
        },
        'properties': {'summary': {'distance': 2790.0, 'duration': 147600.0}},
    }],
}

STOP = {
    'name': 'Flying J #1', 'address': '1 Main St, Chicago, IL',
    'lat': 41.88, 'lon': -87.63,
    'price_per_gallon': 3.459, 'gallons': 35.0, 'cost': 121.07,
    'mile_marker': 350.0, 'miles_from_last_stop': 350.0,
    'fuel_on_arrival_gallons': 0.0, 'distance_from_route_miles': 1.2,
}

PLAN = FuelPlan([STOP], 2790.0, [], 121.07, 35.0, [], 42)
GAP = {'from_mile': 0.0, 'to_mile': 520.0, 'message': 'No fuel station within 10 miles ...'}
BODY = {'origin': 'New York, NY', 'destination': 'Los Angeles, CA'}


@patch('routing.views.ors_client.get_route', return_value=MOCK_GEOJSON)
@patch('routing.views.plan_stops', return_value=PLAN)
class RouteViewTests(TestCase):

    def setUp(self):
        self.client = APIClient()
        self.url    = '/api/route/'
        cache.clear()

    def _post(self, body=BODY):
        return self.client.post(self.url, body, format='json')

    # --- validation ---

    def test_missing_origin_returns_400(self, *_):
        resp = self._post({'destination': 'Los Angeles, CA'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('origin', resp.data)

    def test_missing_destination_returns_400(self, *_):
        resp = self._post({'origin': 'New York, NY'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('destination', resp.data)

    def test_empty_body_returns_400(self, *_):
        self.assertEqual(self._post({}).status_code, 400)

    def test_start_fuel_above_tank_returns_400(self, *_):
        resp = self._post({**BODY, 'start_fuel_gallons': 80})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('start_fuel_gallons', resp.data)

    # --- success path ---

    def test_success_returns_200_with_all_keys(self, *_):
        resp = self._post()
        self.assertEqual(resp.status_code, 200)
        expected = {'fuel_stops', 'total_fuel_cost', 'total_gallons', 'total_distance_miles', 'duration_hours',
                    'route_geojson', 'google_maps_url', 'map_url', 'warnings', 'notes', 'assumptions', 'meta'}
        self.assertEqual(set(resp.data), expected)
        self.assertEqual(resp.data['duration_hours'], 41.0)
        self.assertEqual(resp.data['fuel_stops'][0]['name'], 'Flying J #1')

    def test_uses_road_distance_and_options(self, mock_plan, _gr):
        self._post({**BODY, 'start_fuel_gallons': 20, 'stop_penalty_usd': 0})
        kwargs = mock_plan.call_args.kwargs
        self.assertEqual(kwargs['total_miles'], 2790.0)
        self.assertEqual(kwargs['start_fuel_gallons'], 20)
        self.assertEqual(kwargs['stop_penalty_usd'], 0)

    def test_city_inputs_need_only_the_route_call(self, *_):
        meta = self._post().data['meta']
        self.assertEqual(meta['external_api_calls'], 0)  # get_route is mocked here; see integration tests
        self.assertFalse(meta['cached'])
        self.assertEqual(meta['stations_considered'], 42)

    def test_repeat_request_served_from_plan_cache(self, mock_plan, mock_route):
        self._post()
        second = self._post().data
        self.assertTrue(second['meta']['cached'])
        self.assertEqual(mock_plan.call_count, 1)
        self.assertEqual(mock_route.call_count, 1)

    def test_route_geojson_has_route_endpoints_and_stops(self, *_):
        kinds = [f['properties']['kind'] for f in self._post().data['route_geojson']['features']]
        self.assertEqual(kinds, ['route', 'origin', 'destination', 'fuel_stop'])

    def test_google_maps_url_contains_endpoints_and_stop(self, *_):
        url = self._post().data['google_maps_url']
        self.assertTrue(url.startswith('https://www.google.com/maps/dir/'))
        self.assertIn('New%20York', url)
        self.assertIn('41.88,-87.63', url)

    def test_get_with_query_params(self, *_):
        resp = self.client.get(self.url, BODY)
        self.assertEqual(resp.status_code, 200)

    def test_map_page_renders(self, *_):
        resp = self.client.get('/api/route/map/', BODY)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'leaflet')
        self.assertContains(resp, 'Flying J #1')
        self.assertContains(resp, 'id="plan-data"')

    def test_map_page_shows_errors(self, *_):
        resp = self.client.get('/api/route/map/', {'origin': 'New York, NY'})
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, 'Could not plan this route', status_code=400)

    def test_range_gap_returns_422_and_is_logged(self, mock_plan, _gr):
        mock_plan.side_effect = InfeasibleRouteError([GAP])
        with self.assertLogs('routing.views', level='WARNING') as logs:
            resp = self._post()
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.data['warnings'][0]['to_mile'], 520.0)
        self.assertEqual(logs.records[0].gaps, 1)

    # --- error handling ---

    def test_ors_connection_error_returns_502(self, _ps, mock_route):
        mock_route.side_effect = requests.exceptions.ConnectionError('timeout')
        resp = self._post()
        self.assertEqual(resp.status_code, 502)
        self.assertIn('error', resp.data)

    @patch('routing.views.ors_client.resolve', side_effect=ValueError("Could not geocode: 'Faketown, ZZ'"))
    def test_geocode_value_error_returns_400_and_is_logged(self, *_):
        with self.assertLogs('routing.views', level='WARNING') as logs:
            resp = self._post({'origin': 'Faketown, ZZ', 'destination': 'Los Angeles, CA'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Faketown', logs.records[0].error)

    @patch('routing.views.ors_client.resolve', side_effect=requests.exceptions.HTTPError(
        '503 Server Error: Service Unavailable for url: '
        'https://api.openrouteservice.org/geocode/search?api_key=SECRET123&text=NYC&size=1'
    ))
    def test_502_body_and_log_do_not_leak_api_key(self, *_):
        with self.assertLogs('routing.views', level='ERROR') as logs:
            resp = self._post()
        self.assertEqual(resp.status_code, 502)
        self.assertNotIn('SECRET123', resp.data['error'])
        self.assertIn('api_key=[REDACTED]', resp.data['error'])
        record = logs.records[0]
        self.assertEqual(record.getMessage(), 'Routing service request failed')
        self.assertEqual(record.origin, 'New York, NY')
        self.assertNotIn('SECRET123', record.error)


# ---------------------------------------------------------------------------
# HealthViewTests
# ---------------------------------------------------------------------------

class HealthViewTests(TestCase):

    def setUp(self):
        self.client = APIClient()
        self.url    = '/api/health/'

    def test_returns_200_when_cache_reachable(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {'status': 'ok', 'cache': 'ok'})

    @patch('routing.views.cache.get', return_value=None)
    def test_returns_503_when_cache_read_misses(self, _get):
        # django-redis with IGNORE_EXCEPTIONS turns an outage into a silent miss
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.data['cache'], 'unreachable')

    @patch('routing.views.cache.set', side_effect=ConnectionError('redis down'))
    def test_returns_503_when_cache_raises(self, _set):
        with self.assertLogs('routing.views', level='ERROR') as logs:
            resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 503)
        self.assertIn('redis down', logs.output[0])

    def test_no_auth_required(self):
        resp = self.client.get(self.url)
        self.assertNotIn(resp.status_code, (401, 403))
