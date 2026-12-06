import hashlib
import json
import logging
import re
import time
import urllib.parse
import uuid

import requests
from django.conf import settings
from django.core.cache import cache
from django.shortcuts import render
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from shapely.geometry import LineString

from fuel.optimizer import InfeasibleRouteError, plan_stops

from . import ors_client
from .serializers import HealthResponseSerializer, RouteRequestSerializer, RouteResponseSerializer

logger = logging.getLogger(__name__)


def _maps_url(origin: str, dest: str, stops: list) -> str:
    parts = [origin] + [f"{s['lat']},{s['lon']}" for s in stops] + [dest]
    path  = '/'.join(urllib.parse.quote(p, safe=',') for p in parts)
    return f'https://www.google.com/maps/dir/{path}'


_SECRET_PARAM = re.compile(r'(api_key=)[^&\s]+')


def _redact(message: str) -> str:
    """Strip the ORS API key from upstream error text (requests embeds the full URL)."""
    return _SECRET_PARAM.sub(r'\1[REDACTED]', message)


def _cache_ok() -> bool:
    """Round-trip a value through the cache; False if the backend is unreachable."""
    key   = 'health:ping'
    token = uuid.uuid4().hex
    try:
        cache.set(key, token, timeout=10)
        return cache.get(key) == token
    except Exception:
        logger.exception('Health check cache round-trip raised')
        return False


def _simplify(coords: list, tolerance_deg: float = 0.0005) -> list:
    """Douglas-Peucker (~50 m): the full ORS geometry is ~10x larger and looks identical on a map."""
    if len(coords) < 3:
        return coords
    line = LineString([c[:2] for c in coords]).simplify(tolerance_deg, preserve_topology=False)
    return [[round(x, 5), round(y, 5)] for x, y in line.coords]


def _route_summary(route_geojson: dict) -> tuple[list, float | None, float | None]:
    feature = route_geojson['features'][0]
    summary = feature.get('properties', {}).get('summary', {})
    distance = summary.get('distance')  # miles: the request asks ORS for units=mi
    duration = summary.get('duration')  # seconds
    return (feature['geometry']['coordinates'],
            float(distance) if distance is not None else None,
            float(duration) / 3600 if duration is not None else None)


def _map_geojson(coords: list, origin: tuple, dest: tuple, labels: tuple, stops: list) -> dict:
    features = [{
        'type': 'Feature',
        'geometry': {'type': 'LineString', 'coordinates': _simplify(coords)},
        'properties': {'kind': 'route'},
    }]
    for kind, (lat, lon), label in (('origin', origin, labels[0]), ('destination', dest, labels[1])):
        features.append({'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [lon, lat]},
                         'properties': {'kind': kind, 'label': label}})
    for n, s in enumerate(stops, start=1):
        features.append({
            'type': 'Feature',
            'geometry': {'type': 'Point', 'coordinates': [s['lon'], s['lat']]},
            'properties': {'kind': 'fuel_stop', 'stop_number': n, 'name': s['name'], 'address': s['address'],
                           'price_per_gallon': s['price_per_gallon'], 'gallons': s['gallons'], 'cost': s['cost']},
        })
    return {'type': 'FeatureCollection', 'features': features}


class RoutePlanError(Exception):
    def __init__(self, payload: dict, code: int):
        self.payload, self.code = payload, code


def build_plan(data: dict) -> dict:
    """Validate input and plan the trip. Raises RoutePlanError with the HTTP response to send."""
    serializer = RouteRequestSerializer(data=data)
    if not serializer.is_valid():
        raise RoutePlanError(serializer.errors, status.HTTP_400_BAD_REQUEST)
    v = serializer.validated_data
    origin, dest = v['origin'], v['destination']

    started = time.perf_counter()
    token = ors_client.api_calls.set(0)
    try:
        origin_coords = ors_client.resolve(origin)
        dest_coords   = ors_client.resolve(dest)

        plan_key = 'plan:' + hashlib.sha1(json.dumps(
            [origin_coords, dest_coords, v.get('start_fuel_gallons'), v.get('stop_penalty_usd'),
             getattr(settings, 'ORS_PROFILE', '')]).encode()).hexdigest()
        cached = cache.get(plan_key)
        if cached is not None:
            cached['meta'] = {**cached['meta'], 'cached': True, 'external_api_calls': ors_client.api_calls.get(),
                              'compute_ms': round((time.perf_counter() - started) * 1000, 1)}
            return cached

        route_geojson = ors_client.get_route(origin_coords, dest_coords)
        coords, road_miles, hours = _route_summary(route_geojson)
        plan = plan_stops(coords, total_miles=road_miles,
                          start_fuel_gallons=v.get('start_fuel_gallons', 0.0),
                          stop_penalty_usd=v.get('stop_penalty_usd'))
    except requests.exceptions.RequestException as exc:
        logger.error('Routing service request failed',
                     extra={'origin': origin, 'dest': dest, 'error': _redact(str(exc))})
        raise RoutePlanError({'error': f'Routing service unavailable: {_redact(str(exc))}'},
                             status.HTTP_502_BAD_GATEWAY) from exc
    except ValueError as exc:
        logger.warning('Rejected route request', extra={'origin': origin, 'dest': dest, 'error': str(exc)})
        raise RoutePlanError({'error': str(exc)}, status.HTTP_400_BAD_REQUEST) from exc
    except InfeasibleRouteError as exc:
        logger.warning('Route has stretches with no reachable fuel station',
                       extra={'origin': origin, 'dest': dest, 'gaps': len(exc.warnings)})
        raise RoutePlanError({'error': 'No feasible fuel plan for this route.', 'warnings': exc.warnings},
                             status.HTTP_422_UNPROCESSABLE_ENTITY) from exc
    finally:
        calls = ors_client.api_calls.get()
        ors_client.api_calls.reset(token)

    data = {
        'fuel_stops'          : plan.stops,
        'total_fuel_cost'     : plan.total_cost,
        'total_gallons'       : plan.total_gallons,
        'total_distance_miles': plan.total_miles,
        'duration_hours'      : round(hours, 2) if hours is not None else None,
        'route_geojson'       : _map_geojson(coords, origin_coords, dest_coords, (origin, dest), plan.stops),
        'google_maps_url'     : _maps_url(origin, dest, plan.stops),
        'map_url'             : '/api/route/map/?' + urllib.parse.urlencode({'origin': origin, 'destination': dest}),
        'warnings'            : plan.warnings,
        'notes'               : plan.notes,
        'assumptions'         : {
            'mpg'               : settings.VEHICLE_MPG,
            'range_miles'       : settings.VEHICLE_RANGE_MILES,
            'tank_gallons'      : settings.VEHICLE_RANGE_MILES / settings.VEHICLE_MPG,
            'start_fuel_gallons': v.get('start_fuel_gallons', 0.0),
            'detour_miles'      : settings.MAX_STATION_DETOUR_MILES,
        },
        'meta'                : {
            'external_api_calls' : calls,
            'cached'             : False,
            'stations_considered': plan.stations_considered,
            'compute_ms'         : round((time.perf_counter() - started) * 1000, 1),
        },
    }
    data = RouteResponseSerializer(data).data
    cache.set(plan_key, data, getattr(settings, 'PLAN_CACHE_SECONDS', 3600))
    return data


class HealthView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        responses={200: HealthResponseSerializer, 503: HealthResponseSerializer},
        summary='Service health check',
        description='Returns 200 when the cache backend is reachable, 503 otherwise.',
    )
    def get(self, request):
        if _cache_ok():
            return Response({'status': 'ok', 'cache': 'ok'})
        logger.error('Health check failed: cache unreachable')
        return Response(
            {'status': 'degraded', 'cache': 'unreachable'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )


_ROUTE_DESCRIPTION = (
    'Resolves origin/destination ("City, ST" offline; addresses via ORS), makes one ORS '
    'directions call (cached), then computes the provably cheapest set of fuel stops for a '
    '500-mile-range, 10-MPG vehicle. Returns stops, total cost, a GeoJSON map and a map page URL.'
)


class RouteView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(request=RouteRequestSerializer, responses={200: RouteResponseSerializer},
                   summary='Plan cheapest fuel stops for a US road trip', description=_ROUTE_DESCRIPTION)
    def post(self, request):
        return self._respond(request.data)

    @extend_schema(
        parameters=[OpenApiParameter('origin', str, required=True),
                    OpenApiParameter('destination', str, required=True),
                    OpenApiParameter('start_fuel_gallons', float),
                    OpenApiParameter('stop_penalty_usd', float)],
        responses={200: RouteResponseSerializer},
        summary='Plan cheapest fuel stops (query-string variant)', description=_ROUTE_DESCRIPTION,
    )
    def get(self, request):
        return self._respond(request.query_params.dict())

    @staticmethod
    def _respond(data):
        try:
            return Response(build_plan(data))
        except RoutePlanError as exc:
            return Response(exc.payload, status=exc.code)


def route_map(request):
    """Interactive map (Leaflet + OpenStreetMap) of the same plan; reuses the cached result."""
    try:
        plan, code = build_plan(request.GET.dict()), 200
    except RoutePlanError as exc:
        plan, code = exc.payload, exc.code
    ok = code == 200
    avg = plan['total_fuel_cost'] / plan['total_gallons'] if ok and plan['total_gallons'] else None
    return render(request, 'routing/map.html', {
        'plan': plan, 'plan_json': json.dumps(plan), 'ok': ok, 'avg_price': avg,
        'origin': request.GET.get('origin', ''), 'destination': request.GET.get('destination', ''),
    }, status=code)
