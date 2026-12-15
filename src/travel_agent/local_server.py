"""Local-knowledge MCP server (FastMCP, stdio transport).

Offline tools backed by curated local datasets:
- search_spots: spot search over data/spots.json (curated tier 1) and
  data/spots_extended.json (OpenStreetMap tier 2).
- station_lines: lines serving a station, derived from the network.
- find_rail_route: route and IC fare over data/rail_network_full.json
  (rail_router.py, fares.py).
- estimate_budget: pure-function budget calculator.
- plan_day: the deterministic day planner (planner.py), the same plan the
  web UI shows. With weather="auto" it fetches the Open-Meteo forecast
  (falls back to "no rain" when offline); "rain"/"sun" stay offline.

Run:  python -m travel_agent.local_server
"""
from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from travel_agent import spots as catalogue
from travel_agent.rail_router import _load, get_router

mcp = FastMCP("travel-local")


@mcp.tool()
def search_spots(tag: str = "", area: str = "", near_station: str = "", limit: int = 10) -> dict:
    """Search Tokyo spots by tag, area or proximity to a station.

    Returns at most ``limit`` spots (default 10, max 50), curated (tier 1)
    first, plus ``count``, the number of matches. Tier-1 spots carry
    checked prices and hours; tier-2 (OpenStreetMap) spots have
    ``cost_jpy`` and ``hours`` null -- unknown, not free.

    Args:
        tag: a tag id ("indoor", "food", "nature", "night_view", "shopping",
            ...) or its Japanese / Chinese / English label (屋内, Indoor).
        area: area or station name, e.g. "浅草", "原宿", "新宿".
        near_station: sort by straight-line distance from this station.
        limit: number of spots to return, 1-50.
    """
    return catalogue.search(tag=tag, area=area, near_station=near_station, limit=limit)


@mcp.tool()
def station_lines(station: str) -> dict:
    """List the rail lines serving a major Tokyo station (local dataset).

    Args:
        station: Station name as in the dataset, e.g. "東京", "新宿", "上野".
    """
    station = get_router().canonical(station) or station
    network = _load("rail_network_full.json")
    lines = [name for name, spec in network.items() if station in spec["stations"]]
    if not lines:
        return {"error": f"station not in network: {station}"}
    return {"station": station, "lines": lines}


@mcp.tool()
def find_rail_route(from_station: str, to_station: str) -> dict:
    """Find a rail route between two stations, with its IC fare.

    Dijkstra over the greater-Tokyo rail network (99 lines, 1,008 stations,
    built from MLIT N02 open data); through services count as no transfer,
    and candidate routes are ranked by minutes, transfers and fare. Times
    are estimates (timetable-checked on audited lines, modelled elsewhere)
    with a 5-minute allowance per transfer; not a timetable. Delegates to
    the shared in-process router (rail_router.py).

    Args:
        from_station: e.g. "新宿".
        to_station: e.g. "浅草".
    """
    return get_router().route(from_station, to_station)


@mcp.tool()
def estimate_budget(items: list[dict], people: int = 1) -> dict:
    """Sum a travel budget and split it per person.

    Items whose ``cost_jpy`` is null (unknown, e.g. an OpenStreetMap spot)
    are not counted as free: they are listed under ``unknown_items`` and
    the totals cover the priced items only.

    Args:
        items: List of {"name": str, "cost_jpy": int | null} entries (per-person prices).
        people: Number of travelers, >= 1.
    """
    people = max(1, int(people))
    priced = [i for i in items if i.get("cost_jpy") is not None]
    total_per_person = sum(int(i["cost_jpy"]) for i in priced)
    return {
        "items": items,
        "people": people,
        "total_per_person_jpy": total_per_person,
        "total_group_jpy": total_per_person * people,
        "unknown_items": [i.get("name", "") for i in items if i.get("cost_jpy") is None],
    }


@mcp.tool()
async def plan_day(start_station: str, tags: list[str], budget_jpy: int = 3000, people: int = 1,
                   max_spots: int = 3, start_time: str = "09:30", date: str = "",
                   weather: str = "auto", lang: str = "ja") -> dict:
    """Plan a day trip in Tokyo: spots that match the tags, in an order that
    fits opening hours (closing days and seasonal hours on ``date``), the
    admission budget and the weather, with the rail route and fare of each
    move. Deterministic: the same input gives the same plan. With no stop
    in ``timeline``, ``empty_reason`` says why (closed that day, over budget,
    outdoors in the rain, opening hours), with counts and examples.

    Args:
        start_station: Station to start from, e.g. "上野".
        tags: Interests, e.g. ["art", "history"] or ["美術館"] (ids or labels in ja/zh/en).
        budget_jpy: Admission budget per group in yen (fares are shown, not budgeted).
        people: Number of travellers.
        max_spots: Most spots to visit (1-6).
        start_time: "HH:MM".
        date: "YYYY-MM-DD"; empty for today in Tokyo.
        weather: "auto" (forecast), "rain" (indoor only) or "sun".
        lang: Language of the itinerary text: "ja", "zh" or "en".
    """
    from travel_agent.planner import PlanRequestError, build_timed_plan

    request = {"start_station": start_station, "tags": tags, "budget_jpy": budget_jpy, "people": people,
               "max_spots": max_spots, "start_time": start_time, "lang": lang,
               "assume_rain": {"rain": True, "sun": False}.get(weather)}
    if date:
        request["date"] = date
    tools = {}
    if request["assume_rain"] is None:
        from travel_agent.live_server import CachedWeather

        tools["get_weather"] = _weather.setdefault("tool", CachedWeather())
    try:
        out = await build_timed_plan(tools, request)
    except PlanRequestError as exc:
        return {"error": str(exc), "field": exc.code}
    out.pop("base_plan")  # the planner's full internal state; the rest is the plan
    return out


_weather: dict = {}


if __name__ == "__main__":
    mcp.run()
