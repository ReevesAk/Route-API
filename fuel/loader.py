import csv
from functools import lru_cache
from pathlib import Path

from django.conf import settings

from .geocoder import city_to_coords, normalize_state


def _get(row: dict, *keys: str) -> str:
    for k in keys:
        v = (row.get(k) or '').strip()
        if v:
            return v
    return ''


@lru_cache(maxsize=1)
def load_stations() -> list[dict]:
    """
    Load fuel_prices.csv into station dicts (~6,600 US stations).

    * Rows outside the US (the file includes Canadian provinces) are skipped:
      routes are US-only.
    * Some OPIS IDs appear several times with different prices; the lowest
      price is kept.
    * The CSV has no coordinates, so each stop is placed at its city via
      city_coords.json (lat/lon columns are used when present).
    """
    path = Path(settings.BASE_DIR) / 'fuel_prices.csv'
    best: dict[str, dict] = {}

    with open(path, encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        reader.fieldnames = [h.strip() for h in (reader.fieldnames or [])]
        for raw in reader:
            row = {k.strip(): (v or '').strip() for k, v in raw.items() if k}

            sid = _get(row, 'OPIS Truckstop ID', 'OPIS_TRUCKSTOP_ID', 'ID')
            state = normalize_state(_get(row, 'State', 'STATE'))
            if not sid or state is None:
                continue

            try:
                price = float(_get(row, 'Retail Price', 'RETAIL_PRICE', 'Price'))
            except ValueError:
                continue
            if sid in best and best[sid]['price'] <= price:
                continue

            city = _get(row, 'City', 'CITY')
            try:
                lat = float(_get(row, 'Latitude', 'LAT', 'lat'))
                lon = float(_get(row, 'Longitude', 'LON', 'lng', 'lon'))
            except ValueError:
                coords = city_to_coords(city, state) if city else None
                if coords is None:
                    continue
                lat, lon = coords

            best[sid] = {
                'id'     : sid,
                'name'   : _get(row, 'Truckstop Name', 'TRUCKSTOP_NAME', 'Name'),
                'address': _get(row, 'Address', 'ADDRESS'),
                'city'   : city,
                'state'  : state,
                'lat'    : lat,
                'lon'    : lon,
                'price'  : price,
            }

    return list(best.values())
