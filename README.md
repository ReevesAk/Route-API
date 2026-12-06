# Fuel Route API

A Django 6.1 REST API that plans the **cheapest fuel stops** for a US road trip. Give it a start and finish. It makes **one** routing call, then returns the route as a map, the cost-optimal stops for a **500-mile-range, 10-MPG** vehicle, and the **total fuel cost**.

```
POST /api/route/
  { "origin": "Los Angeles, CA", "destination": "New York, NY" }
```

| | |
|---|---|
| External API calls | **1** per new route (ORS directions); **0** on repeat requests |
| Planning time | ~50 ms for a 2,800-mile route, after the routing call |
| Optimality | Provably cheapest plan, verified against an exact LP solver in the tests |
| Map | GeoJSON in the response, a Google Maps link, and an interactive map page |

---

## How It Works

1. **Locations resolve offline.** `"City, ST"` inputs (also `"City, State"` and `"City, ST 12345, USA"`) are looked up in the bundled `city_coords.json`, so no geocoding API is called. Street addresses fall back to ORS geocoding, which is cached.
2. **One ORS Directions call** returns the driving route and its road distance. It's cached for 24 h in Redis, keyed by coordinates.
3. **Corridor search.** The ~6,600 stations are held in memory as numpy arrays, loaded once at startup. The route is densified to 1-mile spacing and indexed in a KD-tree. Each station within `MAX_STATION_DETOUR_MILES` of the road gets a mile marker along the trip.
4. **Optimal refuelling.** See below.
5. **Response.** Stops, total cost and gallons, a compact GeoJSON map (route plus stops), a Google Maps URL, and a link to `/api/route/map/`. The finished plan is cached too.

### Optimizer algorithm

This is the classic gas-station problem: stations at known positions along a fixed route, a 50-gallon tank (500 mi ÷ 10 MPG), and fuel bought in any amount. At each station:

- If a **cheaper** station is within range, buy **just enough** to reach the nearest one.
- Otherwise, if the destination is within range, buy just enough to finish.
- Otherwise **fill up** (nothing cheaper is reachable) and drive to the cheapest station in range.

This greedy rule is provably optimal. `fuel/test_optimizer.py` checks it against `scipy.optimize.linprog` on 450 random routes.

The pure optimum sometimes stops for 2 gallons just to reach a station 1¢ cheaper. A cleanup pass removes any stop that saves less than `STOP_PENALTY_USD` (default $5). On LA→NYC that cuts 17 stops to 8 for $2.48. Pass `stop_penalty_usd: 0` for the strictly cheapest plan.

### Assumptions

- **The tank is empty at the origin** (override with `start_fuel_gallons`), so `total_fuel_cost` covers every gallon the trip burns. When no listed station is near the origin (the CSV has only 16 California stops, so this happens for LA), fuel for the drive to the first stop is billed at that stop's price. The response says so in `notes`.
- **Station locations.** The CSV has no coordinates, so each stop is placed at its city's centre. That's why the default detour radius is 10 miles. Detour miles aren't added to fuel burn.
- **Data cleanup.** The 620 non-US rows (Canadian provinces) are skipped. Stops listed more than once keep their **lowest** price, leaving 6,626 stations.
- **Impossible routes.** If a stretch of road has no station within one tank's range, the API returns `422` with a `warnings` entry for each gap, rather than an impossible plan.

---

## Setup

### Quick start with Docker

```bash
cp .env.example .env        # add your ORS_API_KEY
docker compose up --build
```

This starts the API under gunicorn on [http://localhost:8000](http://localhost:8000) with a Redis cache. `curl localhost:8000/api/health/` should return `{"status": "ok", "cache": "ok"}`. The image installs dependencies from the hash-pinned `requirements.txt` and runs as a non-root user.

### Without Docker

Requires Python 3.12+. Redis is optional: without `REDIS_URL`, the app uses an in-process cache.

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt        # runtime only
pip install -r requirements-dev.txt    # runtime + test/lint tools
cp .env.example .env                   # add your ORS_API_KEY
python manage.py migrate
python manage.py runserver
```

Get a free ORS API key at [openrouteservice.org](https://openrouteservice.org). Then try `http://localhost:8000/api/route/map/?origin=Los Angeles, CA&destination=New York, NY`, or import `postman_collection.json`.

### Dependencies and lockfiles

`requirements.txt` and `requirements-dev.txt` are hash-pinned lockfiles: every package, including transitive ones, is pinned with `==` and its SHA-256 hashes. To change a dependency, edit `requirements.in` or `requirements-dev.in` and regenerate for Python 3.12, the oldest supported version:

```bash
uv pip compile --python-version 3.12 --generate-hashes --strip-extras requirements.in -o requirements.txt
uv pip compile --python-version 3.12 --generate-hashes --strip-extras requirements-dev.in -o requirements-dev.txt
```

### Data files

Both files are committed next to `manage.py`:

| File | Description |
|------|-------------|
| `fuel_prices.csv` | OPIS truck-stop prices (`OPIS Truckstop ID`, `Truckstop Name`, `Address`, `City`, `State`, `Rack ID`, `Retail Price`) |
| `city_coords.json` | US city → lat/lon, used to place stations and to resolve `"City, ST"` inputs offline |

---

## Running Tests

```bash
pip install -r requirements-dev.txt
python manage.py test
```

The suite runs fully offline: **no Redis, no ORS API key and no network access are needed.** `fuel_route_api/test_runner.py` forces an in-memory cache and a dummy API key, and every ORS call is mocked.

```bash
ruff check .
coverage run manage.py test && coverage report   # fails below 90%
```

CI (`.github/workflows/ci.yml`) runs lint, pip-audit, `manage.py check`, a missing-migrations check, the tests with coverage on Python 3.12 and 3.14, and a Docker smoke test.

---

## API

### `POST /api/route/` (or `GET` with query parameters)

**Request**

```json
{
  "origin": "Los Angeles, CA",
  "destination": "New York, NY",
  "start_fuel_gallons": 0,
  "stop_penalty_usd": 5
}
```

| Field | Required | Notes |
|---|---|---|
| `origin`, `destination` | yes | US locations. `"City, ST"` resolves offline; street addresses use ORS geocoding. 2–200 characters, and they must differ. |
| `start_fuel_gallons` | no | Fuel at departure, 0–50. Default `0` (empty tank). |
| `stop_penalty_usd` | no | Skip a stop unless it saves at least this much. Default from settings (`5`); `0` gives the strictly cheapest plan. |

**Response (200, abridged)**

```json
{
  "fuel_stops": [
    {
      "name": "USA TRAVEL CENTER",
      "address": "I-40, EXIT 48 & US-93, Kingman, AZ",
      "lat": 35.2198, "lon": -113.9298,
      "price_per_gallon": 3.399,
      "gallons": 62.41,
      "cost": 212.15,
      "mile_marker": 304.5,
      "miles_from_last_stop": 304.5,
      "fuel_on_arrival_gallons": 0.0,
      "distance_from_route_miles": 0.0
    }
  ],
  "total_fuel_cost": 851.27,
  "total_gallons": 279.0,
  "total_distance_miles": 2790.0,
  "duration_hours": 41.0,
  "route_geojson": { "type": "FeatureCollection", "features": ["route", "origin", "destination", "fuel stops"] },
  "google_maps_url": "https://www.google.com/maps/dir/...",
  "map_url": "/api/route/map/?origin=Los+Angeles%2C+CA&destination=New+York%2C+NY",
  "warnings": [],
  "notes": ["No listed station near the origin; fuel for the first 304 miles is billed at the first stop's price ..."],
  "assumptions": { "mpg": 10.0, "range_miles": 500, "tank_gallons": 50.0, "start_fuel_gallons": 0.0, "detour_miles": 10.0 },
  "meta": { "external_api_calls": 1, "cached": false, "stations_considered": 367, "compute_ms": 52.3 }
}
```

**Error responses**

| Status | Cause |
|--------|-------|
| 400 | Missing or invalid fields, or a location outside the US |
| 422 | No feasible plan: some stretch has no station within one tank (`warnings` lists each gap) |
| 502 | The ORS geocoding or routing service is unreachable (API key redacted from the message) |

### `GET /api/route/map/?origin=…&destination=…`

An interactive Leaflet/OpenStreetMap page showing the route, numbered fuel stops and the cost breakdown. It reuses the cached plan, so it makes no extra API calls.

### `GET /api/health/`

Round-trips a value through the cache. Returns `200 {"status": "ok", "cache": "ok"}`, or `503 {"status": "degraded", "cache": "unreachable"}`.

### Interactive docs

[http://localhost:8000/api/docs/](http://localhost:8000/api/docs/) serves the Scalar UI; [/api/schema/](http://localhost:8000/api/schema/) serves the OpenAPI schema.

---

## Architecture

```
routing/
  views.py        build_plan(): resolve → route → plan_stops → response (+ plan cache); map page; health
  ors_client.py   offline-first resolve(), ORS geocoding + directions with Redis cache, API-call counter
  serializers.py  request validation and response shaping
  templates/routing/map.html   Leaflet map

fuel/
  loader.py       reads fuel_prices.csv once: US-only, lowest price per stop
  geocoder.py     city_coords.json lookup + "City, ST" parsing
  optimizer.py    corridor KD-tree, optimal greedy, stop-penalty cleanup, plan_stops()
```

### Caching

| Layer | Scope | What's cached |
|-------|-------|---------------|
| Redis (`django-redis`) | Shared, survives restarts | ORS geocoding results and routes (24 h), finished plans (`PLAN_CACHE_SECONDS`) |
| Process memory | Per worker | Parsed stations and their numpy/KD-tree index, warmed in `wsgi.py` |

If Redis is down, `IGNORE_EXCEPTIONS` keeps requests working without the cache.

---

## Assignment Requirements: How Each Is Met

| Requirement | Implementation |
|-------------|----------------|
| Start and finish within the USA | `RouteRequestSerializer` validates both. City lookup is US-only, and ORS geocoding checks `country_a == 'USA'` (otherwise 400). |
| Map of the route | `route_geojson` (route line + stops), `google_maps_url`, and the `/api/route/map/` page |
| Cost-effective fuel stops | `fuel/optimizer.py`: provably optimal greedy, LP-verified, with a configurable stop penalty |
| 500-mile range, multiple stops | Tank = range ÷ MPG. No leg exceeds the range; impossible gaps return 422. |
| Total fuel cost at 10 MPG | `total_fuel_cost` and `total_gallons`, covering every gallon of the trip |
| Use the provided fuel prices | `fuel/loader.py` reads `fuel_prices.csv` (US-only, lowest price per stop) |
| Free map/routing API | OpenRouteService (free tier) for directions, plus OpenStreetMap tiles for the map page |
| Latest stable Django | Django 6.1.4 |
| Fast | Offline geocoding, in-memory KD-tree, ~50 ms planning, Redis-cached routes and plans |
| Few routing API calls | **1** call per new route (reported in `meta.external_api_calls`), 0 for repeats |

---

## Configuration

All settings are optional environment variables (see `.env.example`):

| Setting | Default | Meaning |
|---------|---------|---------|
| `ORS_API_KEY` | | Required for routing |
| `ORS_PROFILE` | `driving-car` | ORS profile; `driving-hgv` gives truck-legal routes |
| `VEHICLE_RANGE_MILES` | 500 | Full-tank range |
| `VEHICLE_MPG` | 10 | Fuel efficiency |
| `MAX_STATION_DETOUR_MILES` | 10 | Max distance from the route for a station |
| `STOP_PENALTY_USD` | 5 | Minimum saving that justifies an extra stop (0 = pure optimum) |
| `FIRST_STOP_WINDOW_MILES` | 50 | With an empty tank, the first stop is within this many miles of the nearest station |
| `PLAN_CACHE_SECONDS` | 3600 | How long a finished plan is cached |
| `REDIS_URL` | | Shared cache; leave empty for the in-process cache |
| `LOG_LEVEL` | `INFO` | Level for the `routing` and `fuel` loggers |

### Logging

The `routing` and `fuel` loggers write one JSON object per line to stderr (`fuel_route_api/log_format.py`), including any `extra=` fields. Upstream errors are logged with the ORS API key redacted.

---

## Dependencies

| Package | Purpose |
|---------|---------|
| `Django` 6.1 | Web framework |
| `djangorestframework` | API views, serializers, validation |
| `drf-spectacular` | OpenAPI schema |
| `django-redis` | Redis cache backend |
| `requests` | ORS HTTP calls |
| `numpy`, `scipy` | Vectorised geometry and the KD-tree corridor search |
| `shapely` | Route simplification for compact map GeoJSON |
| `gunicorn` | Production WSGI server (Docker image) |
| `python-decouple` | `.env` config loading |
