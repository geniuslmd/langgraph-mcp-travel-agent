"""Live-data MCP server (FastMCP, stdio transport).

Tools that call real external APIs (both free, no API key):
- get_weather: Open-Meteo geocoding + forecast.
- plan_walk: walking route between two curated spots via the OSRM foot
  profile on the FOSSGIS server, using the coordinates in data/spots.json.

Run:  python -m travel_agent.live_server
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.parse
import urllib.request

from mcp.server.fastmcp import FastMCP

from travel_agent.paths import DATA_DIR

mcp = FastMCP("travel-live")
USER_AGENT = "travel-agent-demo/0.3 (python urllib)"


def _get_json(url: str, params: dict | None = None, timeout: float = 20) -> dict:
    """GET JSON via stdlib urllib.

    Deliberately not httpx/requests: some sandboxed environments export
    proxy variables (e.g. a NO_PROXY list containing IPv6 literals) that
    make httpx fail with InvalidURL / SSL WRONG_VERSION_NUMBER, while
    urllib's proxy handling copes. Stdlib also keeps the demo dependency-free.
    """
    full = url if not params else f"{url}?{urllib.parse.urlencode(params)}"
    # The FOSSGIS routing policy asks for a valid user agent (and at most
    # one request per second, which a chat agent stays well under).
    req = urllib.request.Request(full, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


@mcp.tool()
def get_weather(city: str, days: int = 3) -> dict:
    """Get a daily weather forecast for a city (Open-Meteo, no API key needed).

    Args:
        city: City name in English, e.g. "Tokyo".
        days: Number of forecast days, 1-7.
    """
    return fetch_forecast(city, days)


def fetch_forecast(city: str, days: int = 3, timeout: float = 20) -> dict:
    """get_weather's implementation; ``timeout`` applies to each HTTP call."""
    days = max(1, min(days, 7))
    geo = _get_json(
        "https://geocoding-api.open-meteo.com/v1/search",
        {"name": city, "count": 1, "language": "en"},
        timeout,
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
        timeout,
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


class CachedWeather:
    """In-process stand-in for the get_weather MCP tool, for the web app.

    Same ``ainvoke`` contract as the MCP tool (it returns the payload dict),
    so the planner cannot tell them apart. Forecasts are cached for
    ``ttl`` seconds (a daily forecast does not change by the minute, and
    Open-Meteo rate-limits shared IPs). A fetch is bounded by ``timeout``
    seconds in total (half of it per HTTP call, so the worker thread does
    not linger either) and then raises TimeoutError, which the planner
    turns into "weather unavailable; assuming no rain". Failures are cached for
    ``fail_ttl`` seconds so an outage does not cost every request the
    full timeout.
    """

    def __init__(self, ttl: float = 3600, timeout: float = 3.0, fail_ttl: float = 300,
                 fetch=None, clock=time.monotonic) -> None:
        self.ttl, self.timeout, self.fail_ttl = ttl, timeout, fail_ttl
        self._fetch = fetch or fetch_forecast
        self._clock = clock
        self._cache: dict[tuple, tuple[float, dict | Exception]] = {}
        self._lock = asyncio.Lock()

    async def ainvoke(self, args: dict) -> dict:
        key = (str(args.get("city", "Tokyo")), int(args.get("days", 1)))
        async with self._lock:  # one fetch at a time; the rest wait for the cache
            hit = self._cache.get(key)
            if hit is not None:
                at, value = hit
                fresh = self._clock() - at < (self.fail_ttl if isinstance(value, Exception) else self.ttl)
                if fresh:
                    if isinstance(value, Exception):
                        raise value
                    return value
            try:
                value = await asyncio.wait_for(
                    asyncio.to_thread(self._fetch, *key, timeout=self.timeout / 2), self.timeout)
            except Exception as exc:  # noqa: BLE001 — cached, then re-raised to the planner
                self._cache[key] = (self._clock(), exc)
                raise
            self._cache[key] = (self._clock(), value)
            return value


OSRM_FOOT = "https://routing.openstreetmap.de/routed-foot/route/v1/foot/"


@mcp.tool()
def plan_walk(from_spot: str, to_spot: str) -> dict:
    """Plan a walking route between two curated spots (tier 1).

    Uses the FOSSGIS OSRM server's foot profile (routing.openstreetmap.de),
    so distance and duration follow footpaths and streets at walking speed.

    Args:
        from_spot: Spot name in Chinese, Japanese or English, e.g. "浅草寺".
        to_spot: Spot name, e.g. "東京スカイツリー" or "Tokyo Skytree".
    """
    spots = {}
    for s in json.loads((DATA_DIR / "spots.json").read_text(encoding="utf-8")):
        for key in ("name", "name_ja", "name_en"):
            if s.get(key):
                spots.setdefault(s[key], s)
    for name in (from_spot, to_spot):
        if name not in spots:
            return {"error": f"spot not in dataset: {name}"}
    a, b = spots[from_spot], spots[to_spot]
    data = _get_json(f"{OSRM_FOOT}{a['lon']},{a['lat']};{b['lon']},{b['lat']}", {"overview": "false"})
    if data.get("code") != "Ok" or not data.get("routes"):
        return {"error": f"no walking route found: {data.get('code')}"}
    route = data["routes"][0]
    return {
        "from": from_spot,
        "to": to_spot,
        "distance_km": round(route["distance"] / 1000, 2),
        "duration_min": round(route["duration"] / 60),
        "source": "OSRM foot profile, FOSSGIS server (routing.openstreetmap.de); map data © OpenStreetMap contributors",
    }


if __name__ == "__main__":
    mcp.run()
