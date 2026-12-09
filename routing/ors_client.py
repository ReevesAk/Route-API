import contextvars
import logging

import requests
from django.conf import settings
from django.core.cache import cache

from fuel.geocoder import resolve_city

# api.openrouteservice.org was retired on 2026-11-24 (HTTP 410); HeiGIT now serves
# the same APIs, with the same keys, under api.heigit.org/<service>/<version>.
_ORS_BASE    = 'https://api.heigit.org/openrouteservice'
_PELIAS_BASE = 'https://api.heigit.org/pelias/v1'

logger = logging.getLogger(__name__)

# Number of real HTTP calls made to ORS while handling the current request.
api_calls: contextvars.ContextVar[int] = contextvars.ContextVar('ors_api_calls', default=0)


def _count_call() -> None:
    api_calls.set(api_calls.get() + 1)


def resolve(text: str) -> tuple[float, float]:
    """
    (lat, lon) for a US location. "City, ST" inputs resolve offline from
    city_coords.json; anything else (street addresses) falls back to ORS geocoding.
    """
    coords = resolve_city(text)
    if coords is not None:
        return coords
    return geocode(text)


def geocode(text: str) -> tuple[float, float]:
    """Return (lat, lon) for a US place-name string via ORS Geocoding API."""
    key = f'ors:geocode:{text.lower().strip()}'
    hit = cache.get(key)
    if hit is not None:
        return tuple(hit)

    logger.info('ORS geocode cache miss', extra={'query': text})
    _count_call()
    resp = requests.get(
        f'{_PELIAS_BASE}/search',
        params={
            'api_key'        : settings.ORS_API_KEY,
            'text'           : text,
            'size'           : 1,
            'boundary.country': 'USA',
        },
        timeout=10,
    )
    resp.raise_for_status()
    features = resp.json().get('features', [])
    if not features:
        logger.warning('ORS geocode returned no results', extra={'query': text})
        raise ValueError(f'Could not geocode: {text!r}')

    props = features[0].get('properties', {})
    if props.get('country_a') != 'USA':
        country = props.get('country', 'unknown country')
        logger.warning('Geocoded location outside US', extra={'query': text, 'country': country})
        raise ValueError(
            f'{text!r} resolved to a location in {country}. '
            'Both origin and destination must be within the United States.'
        )

    lon, lat = features[0]['geometry']['coordinates']
    result = (float(lat), float(lon))
    cache.set(key, list(result))
    return result


def get_route(origin: tuple[float, float], dest: tuple[float, float]) -> dict:
    """
    Fetch a driving route from ORS Directions API — the one external call per new route.
    origin / dest are (lat, lon) tuples.
    Returns a GeoJSON FeatureCollection with LineString geometry and a distance/duration summary.
    """
    profile = getattr(settings, 'ORS_PROFILE', 'driving-car')
    key = f'ors:route:{profile}:{origin[0]:.5f},{origin[1]:.5f}:{dest[0]:.5f},{dest[1]:.5f}'
    hit = cache.get(key)
    if hit is not None:
        return hit

    logger.info('ORS route cache miss', extra={'origin': origin, 'dest': dest})
    _count_call()
    o_lat, o_lon = origin
    d_lat, d_lon = dest
    resp = requests.post(
        f'{_ORS_BASE}/v2/directions/{profile}/geojson',
        headers={
            'Authorization': settings.ORS_API_KEY,
            'Content-Type' : 'application/json',
        },
        json={'coordinates': [[o_lon, o_lat], [d_lon, d_lat]], 'instructions': False, 'units': 'mi'},
        timeout=30,
    )
    resp.raise_for_status()
    result = resp.json()
    cache.set(key, result)
    return result
