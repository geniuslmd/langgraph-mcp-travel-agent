"""Live-data MCP server (FastMCP, stdio transport).

Tools that call real external APIs (both free, no API key):
- get_weather: Open-Meteo geocoding + forecast.
- plan_walk: walking route between two known spots via the OSRM demo
  server, using the coordinates in data/spots.json.

Run:  python src/live_server.py
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from pathlib import Path

from mcp.server.fastmcp import FastMCP

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

mcp = FastMCP("travel-live")


def _get_json(url: str, params: dict | None = None) -> dict:
    """GET JSON via stdlib urllib.

    Deliberately not httpx/requests: some sandboxed environments export
    proxy variables (e.g. a NO_PROXY list containing IPv6 literals) that
    make httpx fail with InvalidURL / SSL WRONG_VERSION_NUMBER, while
    urllib's proxy handling copes. Stdlib also keeps the demo dependency-free.
    """
    full = url if not params else f"{url}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(full, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


@mcp.tool()
def get_weather(city: str, days: int = 3) -> dict:
    """Get a daily weather forecast for a city (Open-Meteo, no API key needed).

    Args:
        city: City name in English, e.g. "Tokyo".
        days: Number of forecast days, 1-7.
    """
    days = max(1, min(days, 7))
    geo = _get_json(
        "https://geocoding-api.open-meteo.com/v1/search",
        {"name": city, "count": 1, "language": "en"},
    )
    if not geo.get("results"):
        return {"error": f"city not found: {city}"}
    place = geo["results"][0]
    fc = _get_json(
        "https://api.open-meteo.com/v1/forecast",
        {
            "latitude": place["latitude"],
            "longitude": place["longitude"],
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "forecast_days": days,
            "timezone": "auto",
        },
    )["daily"]
    forecast = [
        {
            "date": fc["time"][i],
            "temp_max_c": fc["temperature_2m_max"][i],
            "temp_min_c": fc["temperature_2m_min"][i],
            "precip_prob_max_pct": fc["precipitation_probability_max"][i],
        }
        for i in range(len(fc["time"]))
    ]
    return {"city": place["name"], "country": place.get("country"), "forecast": forecast}


@mcp.tool()
def plan_walk(from_spot: str, to_spot: str) -> dict:
    """Plan a walking route between two spots from the local spot dataset.

    Uses the OSRM public demo server with the spots' coordinates, so the
    distance and duration follow real streets, not straight lines.

    Args:
        from_spot: Spot name as in the dataset, e.g. "浅草寺".
        to_spot: Spot name as in the dataset, e.g. "东京晴空塔".
    """
    spots = {
        s["name"]: s
        for s in json.loads((DATA_DIR / "spots.json").read_text(encoding="utf-8"))
    }
    for name in (from_spot, to_spot):
        if name not in spots:
            return {"error": f"spot not in dataset: {name}", "known": sorted(spots)}
    a, b = spots[from_spot], spots[to_spot]
    url = (
        "https://router.project-osrm.org/route/v1/foot/"
        f"{a['lon']},{a['lat']};{b['lon']},{b['lat']}?overview=false"
    )
    data = _get_json(url)
    if data.get("code") != "Ok" or not data.get("routes"):
        return {"error": f"no walking route found: {data.get('code')}"}
    route = data["routes"][0]
    distance_m = route["distance"]
    # The OSRM demo server's foot profile returns a duration of ~32 km/h
    # (verified 2026-12: 1,903 m in 211 s), i.e. its duration is not a
    # walking duration. Use its road-following distance, but estimate the
    # time at a standard 80 m/min planning pace and say so.
    return {
        "from": from_spot,
        "to": to_spot,
        "distance_km": round(distance_m / 1000, 2),
        "duration_min": round(distance_m / 80),
        "source": "Distance: OSRM demo server (real streets). Duration: distance / 80 m/min; OSRM's own foot duration is misconfigured server-side and not used.",
    }


if __name__ == "__main__":
    mcp.run()
