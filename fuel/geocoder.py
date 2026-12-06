"""
Offline US city -> (lat, lon) lookup backed by ``city_coords.json``.

Used twice: to place every truck stop in ``fuel_prices.csv`` (the CSV has no
coordinates), and to resolve "City, ST" route inputs without calling a geocoding
API, so a typical request makes exactly one external call: the route.
"""

import json
import re
from functools import lru_cache
from pathlib import Path

from django.conf import settings

US_STATES = {
    'AL': 'Alabama', 'AK': 'Alaska', 'AZ': 'Arizona', 'AR': 'Arkansas', 'CA': 'California',
    'CO': 'Colorado', 'CT': 'Connecticut', 'DE': 'Delaware', 'DC': 'District of Columbia',
    'FL': 'Florida', 'GA': 'Georgia', 'HI': 'Hawaii', 'ID': 'Idaho', 'IL': 'Illinois',
    'IN': 'Indiana', 'IA': 'Iowa', 'KS': 'Kansas', 'KY': 'Kentucky', 'LA': 'Louisiana',
    'ME': 'Maine', 'MD': 'Maryland', 'MA': 'Massachusetts', 'MI': 'Michigan', 'MN': 'Minnesota',
    'MS': 'Mississippi', 'MO': 'Missouri', 'MT': 'Montana', 'NE': 'Nebraska', 'NV': 'Nevada',
    'NH': 'New Hampshire', 'NJ': 'New Jersey', 'NM': 'New Mexico', 'NY': 'New York',
    'NC': 'North Carolina', 'ND': 'North Dakota', 'OH': 'Ohio', 'OK': 'Oklahoma', 'OR': 'Oregon',
    'PA': 'Pennsylvania', 'RI': 'Rhode Island', 'SC': 'South Carolina', 'SD': 'South Dakota',
    'TN': 'Tennessee', 'TX': 'Texas', 'UT': 'Utah', 'VT': 'Vermont', 'VA': 'Virginia',
    'WA': 'Washington', 'WV': 'West Virginia', 'WI': 'Wisconsin', 'WY': 'Wyoming',
}
_STATE_BY_NAME = {name.upper(): code for code, name in US_STATES.items()}
_COUNTRY_SUFFIXES = {'USA', 'US', 'U.S.', 'U.S.A.', 'UNITED STATES', 'UNITED STATES OF AMERICA'}

_PREFIXES = [
    (r'^(st|ste)\.?\s+', 'saint '),
    (r'^ft\.?\s+', 'fort '),
    (r'^mt\.?\s+', 'mount '),
]


def _key(city: str) -> str:
    """Normalise a city name: "St. Louis" == "Saint Louis", "Winston Salem" == "Winston-Salem"."""
    s = re.sub(r'\s+', ' ', city.lower().strip())
    for pattern, repl in _PREFIXES:
        s = re.sub(pattern, repl, s)
    return re.sub(r'[^a-z0-9]', '', s)


def normalize_state(state: str) -> str | None:
    """'tx' / 'Texas' -> 'TX'; None for anything that isn't a US state."""
    s = state.strip().upper()
    if s in US_STATES:
        return s
    return _STATE_BY_NAME.get(s)


@lru_cache(maxsize=1)
def _load_index() -> dict:
    path = Path(settings.BASE_DIR) / 'city_coords.json'
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    index = {}
    for entry in data:
        key = (_key(entry['city']), entry['state_id'].upper().strip())
        index.setdefault(key, (float(entry['lat']), float(entry['lng'])))
    return index


def city_to_coords(city: str, state: str) -> tuple[float, float] | None:
    """Return (lat, lon) for a US city/state, or None if not found."""
    code = normalize_state(state)
    if code is None:
        return None
    return _load_index().get((_key(city), code))


def parse_city_state(text: str) -> tuple[str, str] | None:
    """
    Split "Austin, TX", "Austin, Texas", "Austin, TX 78701, USA" or "Austin TX"
    into (city, state_code). Returns None for anything else (e.g. street addresses
    are still handled, because only the last two comma parts are used).
    """
    parts = [p.strip() for p in text.split(',') if p.strip()]
    while parts and parts[-1].upper() in _COUNTRY_SUFFIXES:
        parts.pop()
    if len(parts) >= 2:
        state = re.sub(r'\s+\d{5}(-\d{4})?$', '', parts[-1])  # drop a ZIP code
        code = normalize_state(state)
        return (parts[-2], code) if code else None
    if len(parts) == 1 and ' ' in parts[0]:
        city, state = parts[0].rsplit(' ', 1)
        code = normalize_state(state)
        return (city, code) if code else None
    return None


def resolve_city(text: str) -> tuple[float, float] | None:
    """(lat, lon) for a "City, ST"-style string, or None if it isn't one we know."""
    parsed = parse_city_state(text)
    return city_to_coords(*parsed) if parsed else None
