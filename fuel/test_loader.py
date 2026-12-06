import csv
import io
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings

from fuel.geocoder import _load_index, city_to_coords, parse_city_state, resolve_city

# ---------------------------------------------------------------------------
# 1–3  GeocoderTests
# ---------------------------------------------------------------------------

class GeocoderTests(TestCase):

    def setUp(self):
        _load_index.cache_clear()

    def tearDown(self):
        _load_index.cache_clear()

    def _patch_index(self, data):
        return patch('fuel.geocoder._load_index', return_value=data)

    def test_city_found(self):
        index = {('chicago', 'IL'): (41.8781, -87.6298)}
        with self._patch_index(index):
            result = city_to_coords('Chicago', 'IL')
        self.assertEqual(result, (41.8781, -87.6298))

    def test_city_not_found(self):
        with self._patch_index({}):
            result = city_to_coords('Nowhere', 'XX')
        self.assertIsNone(result)

    def test_case_insensitive(self):
        index = {('newyork', 'NY'): (40.7128, -74.0060)}
        with self._patch_index(index):
            result = city_to_coords('NEW YORK', 'ny')
        self.assertEqual(result, (40.7128, -74.0060))

    def test_spelling_variants_match(self):
        # Real data: the CSV says "Winston Salem" / "St. Louis", city_coords.json says
        # "Winston-Salem" / "Saint Louis".
        self.assertIsNotNone(city_to_coords('Winston Salem', 'NC'))
        self.assertIsNotNone(city_to_coords('De Forest', 'WI'))
        self.assertEqual(city_to_coords('St. Louis', 'MO'), city_to_coords('Saint Louis', 'Missouri'))

    def test_non_us_state_returns_none(self):
        self.assertIsNone(city_to_coords('Calgary', 'AB'))


class ParseCityStateTests(TestCase):

    def test_variants(self):
        self.assertEqual(parse_city_state('Austin, TX'), ('Austin', 'TX'))
        self.assertEqual(parse_city_state('Austin, Texas'), ('Austin', 'TX'))
        self.assertEqual(parse_city_state('Austin TX'), ('Austin', 'TX'))
        self.assertEqual(parse_city_state('Austin, TX 78701, USA'), ('Austin', 'TX'))
        self.assertEqual(parse_city_state('100 Congress Ave, Austin, TX'), ('Austin', 'TX'))

    def test_rejects_non_us_or_incomplete(self):
        self.assertIsNone(parse_city_state('Toronto, ON'))
        self.assertIsNone(parse_city_state('Austin'))
        self.assertIsNone(parse_city_state('USA'))

    def test_resolve_city_uses_bundled_coordinates(self):
        lat, lon = resolve_city('Chicago, IL')
        self.assertAlmostEqual(lat, 41.84, delta=0.1)
        self.assertAlmostEqual(lon, -87.68, delta=0.1)
        self.assertIsNone(resolve_city('1600 Pennsylvania Ave NW'))

# ---------------------------------------------------------------------------
# 4–7  LoaderTests
# ---------------------------------------------------------------------------

class LoaderTests(TestCase):

    def _csv(self, rows):
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
        return buf.getvalue()

    def _row(self, sid='1', name='Flying J', city='Chicago', state='IL', price='3.459'):
        return {
            'OPIS Truckstop ID': sid, 'Truckstop Name': name,
            'Address': '100 Hwy 1', 'City': city, 'State': state,
            'Rack ID': '1', 'Retail Price': price,
        }

    @patch('fuel.geocoder._load_index', return_value={('chicago', 'IL'): (41.88, -87.63)})
    def test_loads_stations(self, _mock):
        from fuel.loader import load_stations
        load_stations.cache_clear()
        csv_text = self._csv([self._row()])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'fuel_prices.csv').write_text(csv_text)
            with override_settings(BASE_DIR=tmp):
                stations = load_stations()
        load_stations.cache_clear()
        self.assertEqual(len(stations), 1)
        self.assertEqual(stations[0]['city'], 'Chicago')

    @patch('fuel.geocoder._load_index', return_value={('chicago', 'IL'): (41.88, -87.63)})
    def test_deduplicates_by_id(self, _mock):
        from fuel.loader import load_stations
        load_stations.cache_clear()
        rows = [self._row(sid='42', price='3.50'), self._row(sid='42', name='Cheaper', price='3.25'),
                self._row(sid='42', name='Pricier', price='3.75')]
        csv_text = self._csv(rows)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'fuel_prices.csv').write_text(csv_text)
            with override_settings(BASE_DIR=tmp):
                stations = load_stations()
        load_stations.cache_clear()
        self.assertEqual(len(stations), 1)
        self.assertEqual(stations[0]['price'], 3.25)   # lowest listed price wins
        self.assertEqual(stations[0]['name'], 'Cheaper')

    @patch('fuel.geocoder._load_index', return_value={('chicago', 'IL'): (41.88, -87.63)})
    def test_skips_non_us_rows(self, _mock):
        from fuel.loader import load_stations
        load_stations.cache_clear()
        csv_text = self._csv([self._row(sid='1'), self._row(sid='2', city='Calgary', state='AB')])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'fuel_prices.csv').write_text(csv_text)
            with override_settings(BASE_DIR=tmp):
                stations = load_stations()
        load_stations.cache_clear()
        self.assertEqual([s['id'] for s in stations], ['1'])

    @patch('fuel.geocoder._load_index', return_value={('chicago', 'IL'): (41.88, -87.63)})
    def test_skips_invalid_price(self, _mock):
        from fuel.loader import load_stations
        load_stations.cache_clear()
        rows = [self._row(sid='1', price='3.459'), self._row(sid='2', price='N/A')]
        csv_text = self._csv(rows)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'fuel_prices.csv').write_text(csv_text)
            with override_settings(BASE_DIR=tmp):
                stations = load_stations()
        load_stations.cache_clear()
        self.assertEqual(len(stations), 1)

    @patch('fuel.geocoder._load_index', return_value={('chicago', 'IL'): (41.88, -87.63)})
    def test_uses_geocoder_for_missing_coords(self, _mock):
        from fuel.loader import load_stations
        load_stations.cache_clear()
        csv_text = self._csv([self._row()])  # no lat/lon columns
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'fuel_prices.csv').write_text(csv_text)
            with override_settings(BASE_DIR=tmp):
                stations = load_stations()
        load_stations.cache_clear()
        self.assertAlmostEqual(stations[0]['lat'], 41.88)
        self.assertAlmostEqual(stations[0]['lon'], -87.63)
