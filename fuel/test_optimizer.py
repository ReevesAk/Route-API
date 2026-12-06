import random
from itertools import pairwise
from unittest.mock import patch

import numpy as np
from django.test import SimpleTestCase, override_settings
from scipy.optimize import linprog

from fuel import optimizer
from fuel.optimizer import (
    Candidate,
    InfeasibleRouteError,
    optimal_plan,
    plan_stops,
    with_stop_penalty,
)

VEHICLE = dict(VEHICLE_RANGE_MILES=500, VEHICLE_MPG=10, MAX_STATION_DETOUR_MILES=30,
               STOP_PENALTY_USD=0, FIRST_STOP_WINDOW_MILES=50)

# Due north along lon 0: one degree of latitude is ~69.1 miles.
STRAIGHT_COORDS = [[0.0, float(lat)] for lat in range(0, 11)]    # ~691 mi
LONG_COORDS     = [[0.0, float(lat)] for lat in range(0, 23)]    # ~1520 mi


def _station(lat, lon=0.05, price=3.50, sid='1', name=None):
    return {'id': sid, 'name': name or f'Stop {sid}', 'address': '1 Hwy', 'city': 'Town',
            'state': 'TX', 'lat': lat, 'lon': lon, 'price': price}


def lp_optimum(stations, total, cap, mpg, f0):
    """Exact optimum via linear programming: fuel is a continuous quantity."""
    stations = sorted(stations, key=lambda s: s.mile)
    n = len(stations)
    if n == 0:
        return 0.0 if f0 * mpg >= total else None
    A, b = [], []
    for j, s in enumerate(stations):
        A.append([-1.0 if i < j else 0.0 for i in range(n)])   # arrive with >= 0 fuel
        b.append(f0 - s.mile / mpg)
        A.append([1.0 if i <= j else 0.0 for i in range(n)])   # never exceed the tank
        b.append(cap - f0 + s.mile / mpg)
    A.append([-1.0] * n)                                        # reach the destination
    b.append(f0 - total / mpg)
    res = linprog([s.price for s in stations], A_ub=A, b_ub=b, bounds=[(0, None)] * n, method='highs')
    return res.fun if res.success else None


class OptimalPlanTests(SimpleTestCase):
    """The pure optimizer on stations at known mile markers."""

    def test_short_trip_with_full_tank_needs_no_stops(self):
        plan = optimal_plan([Candidate(100, 3.0)], 300, start_fuel=50)
        self.assertEqual(plan.stops, [])
        self.assertEqual(plan.total_cost, 0)

    def test_empty_tank_buys_all_trip_fuel(self):
        plan = optimal_plan([Candidate(0, 3.0), Candidate(250, 4.0)], 400)
        self.assertAlmostEqual(plan.total_gallons, 40.0)
        self.assertAlmostEqual(plan.total_cost, 120.0)

    def test_buys_just_enough_to_reach_cheaper_station(self):
        plan = optimal_plan([Candidate(0, 4.0), Candidate(100, 3.0)], 500)
        self.assertEqual([round(s.gallons, 6) for s in plan.stops], [10.0, 40.0])
        self.assertAlmostEqual(plan.total_cost, 10 * 4 + 40 * 3)

    def test_fills_up_before_expensive_stretch(self):
        plan = optimal_plan([Candidate(0, 3.0), Candidate(400, 5.0), Candidate(600, 3.5)], 900)
        self.assertAlmostEqual(plan.stops[0].gallons, 50.0)
        self.assertAlmostEqual(plan.total_cost, 50 * 3.0 + 10 * 5.0 + 30 * 3.5)

    def test_lead_miles_to_first_stop_are_billed(self):
        plan = optimal_plan([Candidate(20, 3.0)], 300)
        self.assertAlmostEqual(plan.total_gallons, 30.0)

    def test_first_stop_window_starts_at_nearest_station(self):
        plan = optimal_plan([Candidate(120, 3.0), Candidate(160, 2.0)], 300)
        self.assertEqual(plan.stops[0].candidate.mile, 160)
        self.assertAlmostEqual(plan.total_gallons, 30.0)

    def test_gap_longer_than_range_is_infeasible(self):
        with self.assertRaises(InfeasibleRouteError):
            optimal_plan([Candidate(0, 3.0), Candidate(520, 3.0)], 900)
        with self.assertRaises(InfeasibleRouteError):
            optimal_plan([Candidate(520, 3.0)], 900)

    def test_start_fuel_outside_tank_is_rejected(self):
        with self.assertRaises(ValueError):
            optimal_plan([Candidate(0, 3.0)], 100, start_fuel=60)

    def test_stop_penalty_drops_tiny_top_ups(self):
        # The pure optimum stops at mile 480 for 2 gal only to reach a 1c-cheaper station.
        stations = [Candidate(0, 3.00), Candidate(480, 3.40), Candidate(520, 3.39)]
        pure = optimal_plan(stations, 970)
        merged = with_stop_penalty(stations, 970, penalty=5)
        self.assertEqual(len(pure.stops), 3)
        self.assertAlmostEqual(pure.stops[1].gallons, 2.0)
        self.assertEqual(len(merged.stops), 2)
        self.assertLessEqual(merged.total_cost - pure.total_cost, 5)
        self.assertAlmostEqual(merged.total_gallons, pure.total_gallons)

    def test_matches_linear_programming_with_fuel_on_board(self):
        rng = random.Random(42)
        for _ in range(300):
            total = rng.uniform(300, 3000)
            stations = [Candidate(rng.uniform(0, total), round(rng.uniform(2.7, 4.5), 3))
                        for _ in range(rng.randint(5, 60))]
            f0 = rng.choice([50.0, rng.uniform(5, 50)])
            expected = lp_optimum(stations, total, 50, 10, f0)
            try:
                got = optimal_plan(stations, total, start_fuel=f0).total_cost
            except InfeasibleRouteError:
                got = None
            if expected is None:
                self.assertIsNone(got)
            else:
                self.assertAlmostEqual(got, expected, places=6)

    def test_matches_linear_programming_from_empty_tank(self):
        rng = random.Random(7)
        for _ in range(150):
            total = rng.uniform(300, 2500)
            stations = [Candidate(rng.uniform(0, total), round(rng.uniform(2.7, 4.5), 3))
                        for _ in range(rng.randint(5, 50))]
            stations.append(Candidate(rng.uniform(0, 50), round(rng.uniform(2.7, 4.5), 3)))
            window = min(s.mile for s in stations) + 50
            best = None
            for first in (s for s in stations if s.mile <= window):
                shifted = [Candidate(s.mile - first.mile, s.price) for s in stations if s.mile >= first.mile]
                rest = lp_optimum(shifted, total - first.mile, 50, 10, 0.0)
                if rest is not None:
                    cost = rest + first.mile / 10 * first.price
                    best = cost if best is None else min(best, cost)
            try:
                got = optimal_plan(stations, total).total_cost
            except InfeasibleRouteError:
                got = None
            if best is None:
                self.assertIsNone(got)
            else:
                self.assertAlmostEqual(got, best, places=6)


@override_settings(**VEHICLE)
class PlanStopsTests(SimpleTestCase):
    """plan_stops: corridor search + optimizer + response shaping."""

    def test_empty_or_single_point_route_returns_no_stops(self):
        self.assertEqual(plan_stops([], stations=[]).stops, [])
        self.assertEqual(plan_stops([[0.0, 0.0]], stations=[]).stops, [])

    def test_picks_cheapest_reachable_station(self):
        stations = [_station(1.0, price=3.80, sid='a'), _station(2.0, price=3.10, sid='b'),
                    _station(7.0, price=3.90, sid='c')]
        plan = plan_stops(STRAIGHT_COORDS, stations=stations)
        # Empty tank: buy at 'a' (only station near the start) just enough to reach cheaper 'b',
        # fill up at 'b', and top up the remainder at pricey 'c'.
        self.assertEqual([s['name'] for s in plan.stops], ['Stop a', 'Stop b', 'Stop c'])
        self.assertAlmostEqual(plan.stops[0]['gallons'], 13.8, delta=0.2)  # 69 mi lead + 69 mi
        self.assertAlmostEqual(plan.stops[1]['gallons'], 50.0)
        self.assertAlmostEqual(plan.total_gallons, plan.total_miles / 10, places=1)
        self.assertAlmostEqual(plan.total_cost, sum(s['cost'] for s in plan.stops), places=1)

    def test_stop_fields_present(self):
        plan = plan_stops(STRAIGHT_COORDS, stations=[_station(0.5), _station(5.0, sid='2')])
        expected = {'name', 'address', 'lat', 'lon', 'price_per_gallon', 'gallons', 'cost', 'mile_marker',
                    'miles_from_last_stop', 'fuel_on_arrival_gallons', 'distance_from_route_miles'}
        self.assertEqual(set(plan.stops[0]), expected)
        self.assertEqual(plan.stops[0]['address'], '1 Hwy, Town, TX')

    def test_no_leg_exceeds_vehicle_range(self):
        stations = [_station(float(lat), price=3.0 + (lat % 3) / 10, sid=str(lat)) for lat in range(23)]
        plan = plan_stops(LONG_COORDS, stations=stations)
        marks = [0] + [s['mile_marker'] for s in plan.stops] + [plan.total_miles]
        self.assertTrue(all(b - a <= 500.01 for a, b in pairwise(marks)))
        self.assertGreaterEqual(len(plan.stops), 3)

    def test_uses_road_distance_from_routing_api(self):
        plan = plan_stops(STRAIGHT_COORDS, stations=[_station(0.2), _station(5.0, sid='2')],
                          total_miles=720.0)
        self.assertEqual(plan.total_miles, 720.0)
        self.assertAlmostEqual(plan.total_gallons, 72.0)

    def test_station_outside_detour_is_ignored(self):
        near = _station(0.3, lon=0.40, sid='near')    # ~28 mi east
        far = _station(0.3, lon=0.50, price=1.0, sid='far')  # ~35 mi east, cheaper
        plan = plan_stops(STRAIGHT_COORDS[:6], stations=[near, far])
        self.assertEqual([s['name'] for s in plan.stops], ['Stop near'])
        self.assertAlmostEqual(plan.stops[0]['distance_from_route_miles'], 27.6, delta=0.5)

    def test_detour_widens_with_latitude(self):
        route = [[0.0, float(lat)] for lat in range(44, 51)]
        within = plan_stops(route, stations=[_station(44.5, lon=0.55)])  # ~27 mi east at 44.5N
        self.assertEqual(len(within.stops), 1)
        with self.assertRaises(InfeasibleRouteError):
            plan_stops(route, stations=[_station(44.5, lon=0.75)])      # ~37 mi east

    def test_unreachable_gap_raises_with_warnings(self):
        with self.assertRaises(InfeasibleRouteError) as ctx:
            plan_stops(LONG_COORDS, stations=[_station(0.5)])
        warning = ctx.exception.warnings[0]
        self.assertGreater(warning['to_mile'] - warning['from_mile'], 500)
        self.assertIn('No fuel station within 30 miles', warning['message'])

    def test_note_when_first_stop_is_far_from_origin(self):
        plan = plan_stops(STRAIGHT_COORDS, stations=[_station(3.0), _station(8.0, sid='2')])
        self.assertEqual(len(plan.notes), 1)
        self.assertIn('first', plan.notes[0])

    def test_start_fuel_reduces_gallons_bought(self):
        stations = [_station(1.0), _station(5.0, sid='2')]
        empty = plan_stops(STRAIGHT_COORDS, stations=stations)
        full = plan_stops(STRAIGHT_COORDS, stations=stations, start_fuel_gallons=50)
        self.assertAlmostEqual(empty.total_gallons - full.total_gallons, 50, delta=0.1)

    def test_stop_penalty_setting_and_override(self):
        stations = [_station(0.0, price=3.01, sid='a'), _station(0.3, price=3.00, sid='b'),
                    _station(6.0, price=3.5, sid='c')]
        with override_settings(STOP_PENALTY_USD=5):
            self.assertEqual(len(plan_stops(STRAIGHT_COORDS, stations=stations).stops), 2)
        self.assertEqual(len(plan_stops(STRAIGHT_COORDS, stations=stations, stop_penalty_usd=0).stops), 2)

    @patch('fuel.optimizer.load_stations')
    def test_loads_shared_index_when_no_stations_given(self, mock_load):
        mock_load.return_value = [_station(0.5), _station(5.0, sid='2')]
        optimizer._index = None
        self.addCleanup(setattr, optimizer, '_index', None)
        plan_stops(STRAIGHT_COORDS)
        plan_stops(STRAIGHT_COORDS)
        mock_load.assert_called_once()


class GeometryTests(SimpleTestCase):
    def test_densify_keeps_endpoints_and_spacing(self):
        coords = np.array([[0.0, 0.0], [0.0, 2.0]])
        dense, cum = optimizer._densify(coords, step_mi=1.0)
        self.assertEqual(dense[0].tolist(), [0.0, 0.0])
        self.assertEqual(dense[-1].tolist(), [0.0, 2.0])
        self.assertTrue(np.all(np.diff(cum) <= 1.0 + 1e-9))
        self.assertAlmostEqual(cum[-1], 138.2, delta=0.5)
