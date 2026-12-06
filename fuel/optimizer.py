"""
Cheapest fuel plan along a route.

Three steps:

1. **Corridor search.** The route is densified to 1-mile spacing and indexed in a
   KD-tree on the unit sphere. Every station within ``MAX_STATION_DETOUR_MILES``
   is snapped to its nearest route point, giving its mile marker along the trip.
2. **Optimal refuelling.** This is the classic gas-station problem on a line (fixed
   station positions, buy any amount, tank of ``range / mpg`` gallons). Greedy is
   provably optimal: if a cheaper station is within range, buy just enough to reach
   the *nearest* one; otherwise fill up and go to the cheapest station in range —
   or buy just enough to finish when the destination is in range. The tests check
   it against an exact linear-programming solver.
3. **Stop cleanup.** The pure optimum sometimes stops for 2 gallons to reach a station
   a cent cheaper. Stops saving less than ``STOP_PENALTY_USD`` each are removed.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from itertools import pairwise
from typing import NamedTuple, Sequence

import numpy as np
from django.conf import settings
from scipy.spatial import cKDTree

from .loader import load_stations

EARTH_RADIUS_MI = 3958.8
EPS = 1e-9


class InfeasibleRouteError(Exception):
    """A stretch of the route has no reachable station within one tank."""

    def __init__(self, warnings: list[dict]):
        self.warnings = warnings
        super().__init__('; '.join(w['message'] for w in warnings))


class FuelPlan(NamedTuple):
    stops: list[dict]
    total_miles: float
    warnings: list[dict]   # gaps where no station was reachable on one tank
    total_cost: float = 0.0
    total_gallons: float = 0.0
    notes: list[str] = []
    stations_considered: int = 0


# --------------------------------------------------------------------------- geometry

def _haversine(lat1, lon1, lat2, lon2):
    """Vectorised great-circle distance in miles."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_MI * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def _xyz(lat, lon):
    lat, lon = np.radians(np.asarray(lat, float)), np.radians(np.asarray(lon, float))
    return np.column_stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)))


def _densify(coords: np.ndarray, step_mi: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """[lon, lat] polyline -> (points no more than step_mi apart, cumulative miles)."""
    seg = _haversine(coords[:-1, 1], coords[:-1, 0], coords[1:, 1], coords[1:, 0])
    parts = [coords[:1]]
    for i, n in enumerate(np.maximum(1, np.ceil(seg / step_mi).astype(int))):
        t = np.arange(1, n + 1)[:, None] / n
        parts.append(coords[i] + (coords[i + 1] - coords[i]) * t)
    dense = np.vstack(parts)
    d = _haversine(dense[:-1, 1], dense[:-1, 0], dense[1:, 1], dense[1:, 0])
    return dense, np.concatenate(([0.0], np.cumsum(d)))


class StationIndex:
    """All stations as numpy arrays, built once per process."""

    def __init__(self, stations: list[dict]):
        self.stations = stations
        self.lat = np.array([s['lat'] for s in stations], float)
        self.lon = np.array([s['lon'] for s in stations], float)

    def near_route(self, coords: np.ndarray, detour_mi: float, scale_to_miles: float | None = None):
        """Yield (station, mile_marker, miles_off_route) for stations near the route."""
        if len(coords) < 2 or not self.stations:
            return []
        dense, cum = _densify(coords)
        if scale_to_miles and cum[-1] > 0:
            cum = cum * (scale_to_miles / cum[-1])  # align with the road distance

        # Box around the route padded by the detour; a degree of longitude narrows with latitude.
        lat_pad = detour_mi / 69.0 + 0.05
        max_lat = min(float(np.abs(dense[:, 1]).max()) + lat_pad, 89.0)
        lon_pad = detour_mi / (69.17 * np.cos(np.radians(max_lat))) + 0.05
        lon_lo, lat_lo = dense.min(0) - (lon_pad, lat_pad)
        lon_hi, lat_hi = dense.max(0) + (lon_pad, lat_pad)
        box = np.nonzero((self.lat >= lat_lo) & (self.lat <= lat_hi)
                         & (self.lon >= lon_lo) & (self.lon <= lon_hi))[0]
        if not len(box):
            return []
        chord_limit = 2 * np.sin(detour_mi / (2 * EARTH_RADIUS_MI))
        dist, nearest = cKDTree(_xyz(dense[:, 1], dense[:, 0])).query(
            _xyz(self.lat[box], self.lon[box]), distance_upper_bound=chord_limit)
        hit = np.isfinite(dist)
        off = 2 * EARTH_RADIUS_MI * np.arcsin(np.clip(dist[hit] / 2, 0, 1))
        return [(self.stations[i], float(m), float(o))
                for i, m, o in zip(box[hit], cum[nearest[hit]], off, strict=True)]


_lock = threading.Lock()
_index: StationIndex | None = None


def get_index() -> StationIndex:
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                _index = StationIndex(load_stations())
    return _index


# --------------------------------------------------------------------------- optimizer

@dataclass(frozen=True)
class Candidate:
    mile: float
    price: float
    ref: object = None


@dataclass
class Stop:
    candidate: Candidate
    gallons: float
    cost: float
    fuel_on_arrival: float


@dataclass
class Plan:
    stops: list[Stop] = field(default_factory=list)
    total_gallons: float = 0.0
    total_cost: float = 0.0


def _gaps(stations: Sequence[Candidate], total: float, max_range: float, detour_mi: float) -> list[dict]:
    marks = [0.0] + sorted(s.mile for s in stations) + [total]
    return [{
        'from_mile': round(a, 1),
        'to_mile'  : round(b, 1),
        'message'  : (f'No fuel station within {detour_mi:g} miles of the route between mile {a:.0f} '
                      f'and mile {b:.0f}; the vehicle cannot cover this stretch on one '
                      f'{max_range:g}-mile tank.'),
    } for a, b in pairwise(marks) if b - a > max_range + EPS]


def _greedy(stations, start, fuel, total, capacity, mpg) -> Plan:
    plan, i, n = Plan(), start, len(stations)
    while True:
        here = stations[i]
        can_buy = here.price != float('inf')  # the virtual origin sells nothing
        reach = capacity * mpg if can_buy else fuel * mpg
        to_dest = total - here.mile
        if not can_buy and to_dest <= reach + EPS:
            return plan

        reachable, j = [], i + 1
        while j < n and stations[j].mile - here.mile <= reach + EPS:
            reachable.append(j)
            j += 1
        cheaper = next((k for k in reachable if stations[k].price < here.price), None)

        if cheaper is not None:
            buy, nxt = max(0.0, (stations[cheaper].mile - here.mile) / mpg - fuel), cheaper
        elif to_dest <= capacity * mpg + EPS:
            buy, nxt = max(0.0, to_dest / mpg - fuel), None
        elif reachable:
            buy = capacity - fuel
            nxt = min(reachable, key=lambda k: (stations[k].price, stations[k].mile))
        else:
            raise InfeasibleRouteError([{
                'from_mile': round(here.mile, 1), 'to_mile': round(here.mile + reach, 1),
                'message': f'No fuel station reachable after mile {here.mile:.0f}.',
            }])

        if buy > EPS:
            plan.stops.append(Stop(here, buy, buy * here.price, fuel))
            plan.total_gallons += buy
            plan.total_cost += buy * here.price
        fuel += buy
        if nxt is None:
            return plan
        fuel -= (stations[nxt].mile - here.mile) / mpg
        i = nxt


def optimal_plan(stations: Sequence[Candidate], total_miles: float, max_range: float = 500,
                 mpg: float = 10, start_fuel: float = 0.0, first_stop_window: float = 50) -> Plan:
    """
    Cheapest plan for a trip of total_miles.

    start_fuel == 0 means an empty tank at the origin: the first stop is one of the
    stations within first_stop_window miles of the nearest listed station, and the
    drive to it is billed at its price, so the total covers every gallon burned.
    """
    capacity = max_range / mpg
    if not 0 <= start_fuel <= capacity + EPS:
        raise ValueError(f'start_fuel must be between 0 and {capacity:g} gallons.')
    ordered = sorted((s for s in stations if -EPS <= s.mile <= total_miles + EPS),
                     key=lambda s: (s.mile, s.price))

    if start_fuel > 0:
        origin = Candidate(0.0, float('inf'))
        return _greedy([origin, *ordered], 0, start_fuel, total_miles, capacity, mpg)

    if not ordered or ordered[0].mile > max_range + EPS:
        raise InfeasibleRouteError(_gaps(ordered, total_miles, max_range, 0) or [{
            'from_mile': 0.0, 'to_mile': round(total_miles, 1),
            'message': 'No fuel station along the route.'}])
    window = min(ordered[0].mile + first_stop_window, max_range)

    best, error = None, None
    for k in (k for k, s in enumerate(ordered) if s.mile <= window + EPS):
        first = ordered[k]
        try:
            plan = _greedy(ordered, k, 0.0, total_miles, capacity, mpg)
        except InfeasibleRouteError as exc:
            error = exc
            continue
        lead = first.mile / mpg  # fuel for origin -> first stop, billed at the first stop
        if lead > EPS:
            if plan.stops and plan.stops[0].candidate is first:
                plan.stops[0].gallons += lead
                plan.stops[0].cost += lead * first.price
            else:
                plan.stops.insert(0, Stop(first, lead, lead * first.price, 0.0))
            plan.total_gallons += lead
            plan.total_cost += lead * first.price
        if best is None or plan.total_cost < best.total_cost - EPS:
            best = plan
    if best is None:
        raise error
    return best


def with_stop_penalty(stations: Sequence[Candidate], total_miles: float, penalty: float,
                      max_rounds: int = 25, **kwargs) -> Plan:
    """Drop stops that save less than ``penalty`` dollars each (0 = pure optimum)."""
    plan = optimal_plan(stations, total_miles, **kwargs)
    if penalty <= 0:
        return plan
    pool = list(stations)
    for _ in range(max_rounds):
        for stop in sorted(plan.stops, key=lambda s: s.gallons):
            trial_pool = [s for s in pool if s is not stop.candidate]
            try:
                trial = optimal_plan(trial_pool, total_miles, **kwargs)
            except InfeasibleRouteError:
                continue
            saved = len(plan.stops) - len(trial.stops)
            if saved > 0 and trial.total_cost - plan.total_cost <= penalty * saved + EPS:
                plan, pool = trial, trial_pool
                break
        else:
            break
    return plan


# --------------------------------------------------------------------------- entry point

def plan_stops(route_coords: list, stations: list | None = None, total_miles: float | None = None,
               start_fuel_gallons: float = 0.0, stop_penalty_usd: float | None = None) -> FuelPlan:
    """
    Plan the cheapest fuel stops along route_coords ([lon, lat] pairs from ORS).

    total_miles is the road distance reported by the routing API; when omitted it
    is measured from the geometry. Raises InfeasibleRouteError when some stretch
    has no station within one tank of range.
    """
    max_range = float(getattr(settings, 'VEHICLE_RANGE_MILES', 500))
    mpg       = float(getattr(settings, 'VEHICLE_MPG', 10))
    detour_mi = float(getattr(settings, 'MAX_STATION_DETOUR_MILES', 10))
    window    = float(getattr(settings, 'FIRST_STOP_WINDOW_MILES', 50))
    penalty   = (stop_penalty_usd if stop_penalty_usd is not None
                 else float(getattr(settings, 'STOP_PENALTY_USD', 5)))

    if not route_coords or len(route_coords) < 2:
        return FuelPlan([], 0.0, [])

    coords = np.asarray(route_coords, float)[:, :2]
    if total_miles is None:
        total_miles = float(_haversine(coords[:-1, 1], coords[:-1, 0], coords[1:, 1], coords[1:, 0]).sum())

    index = get_index() if stations is None else StationIndex(stations)
    near = index.near_route(coords, detour_mi, scale_to_miles=total_miles)
    candidates = [Candidate(mile, st['price'], (st, off)) for st, mile, off in near]

    gaps = _gaps(candidates, total_miles, max_range, detour_mi)
    if gaps:
        raise InfeasibleRouteError(gaps)

    plan = with_stop_penalty(candidates, total_miles, penalty, max_range=max_range, mpg=mpg,
                             start_fuel=start_fuel_gallons, first_stop_window=window)

    stops, last_mile = [], 0.0
    for stop in plan.stops:
        st, off = stop.candidate.ref
        stops.append({
            'name'                    : st['name'],
            'address'                 : ', '.join(filter(None, [st['address'], st['city'], st['state']])),
            'lat'                     : st['lat'],
            'lon'                     : st['lon'],
            'price_per_gallon'        : round(stop.candidate.price, 3),
            'gallons'                 : round(stop.gallons, 2),
            'cost'                    : round(stop.cost + EPS, 2),
            'mile_marker'             : round(stop.candidate.mile, 1),
            'miles_from_last_stop'    : round(stop.candidate.mile - last_mile, 1),
            'fuel_on_arrival_gallons' : round(stop.fuel_on_arrival, 2),
            'distance_from_route_miles': round(off, 1),
        })
        last_mile = stop.candidate.mile

    notes = []
    if start_fuel_gallons == 0 and stops and stops[0]['mile_marker'] > 25:
        notes.append(f"No listed station near the origin; fuel for the first {stops[0]['mile_marker']:.0f} "
                     "miles is billed at the first stop's price so the total covers the whole trip.")

    return FuelPlan(stops, round(total_miles, 1), [], round(plan.total_cost + EPS, 2),
                    round(plan.total_gallons, 2), notes, len(candidates))
