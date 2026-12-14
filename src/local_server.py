"""Local-knowledge MCP server (FastMCP, stdio transport).

Offline tools backed by curated local datasets:
- search_spots: spot search over data/spots.json (curated tier 1) and
  data/spots_extended.json (OpenStreetMap tier 2).
- station_lines: lines serving a station, derived from the network.
- find_rail_route: real route search over data/rail_network_full.json —
  Dijkstra shortest path with a transfer penalty, grouped into legs.
- estimate_budget: pure-function budget calculator.

Run:  python src/local_server.py
"""
from __future__ import annotations

from pathlib import Path

from mcp.server.fastmcp import FastMCP

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

mcp = FastMCP("travel-local")

from rail_router import _load, get_router  # noqa: E402  (_load reads each file once)

_SPOTS: list[dict] | None = None


def _all_spots() -> list[dict]:
    """Tier 1 + tier 2 spots, parsed once per process (tier 2 is ~8 MB)."""
    global _SPOTS
    if _SPOTS is None:
        spots = list(_load("spots.json"))
        if (DATA_DIR / "spots_extended.json").exists():
            spots += _load("spots_extended.json")
        _SPOTS = spots
    return _SPOTS


@mcp.tool()
def search_spots(tag: str = "", area: str = "") -> dict:
    """Search Tokyo spots by tag and/or area. Empty filters return all spots.

    Args:
        tag: e.g. "室内", "美食", "自然", "夜景", "购物".
        area: e.g. "浅草", "原宿", "新宿".
    """
    hits = [
        s
        for s in _all_spots()
        if (not tag or tag in s["tags"]) and (not area or area == s["area"])
    ]
    return {"count": len(hits), "spots": hits}


@mcp.tool()
def station_lines(station: str) -> dict:
    """List the rail lines serving a major Tokyo station (local dataset).

    Args:
        station: Station name as in the dataset, e.g. "东京", "新宿", "上野".
    """
    network = _load("rail_network_full.json")
    lines = [name for name, spec in network.items() if station in spec["stations"]]
    if not lines:
        return {"error": f"station not in network: {station}"}
    return {"station": station, "lines": lines}


@mcp.tool()
def find_rail_route(from_station: str, to_station: str) -> dict:
    """Find the fastest rail route between two stations in the local network.

    Shortest-path search (Dijkstra) over the greater-Tokyo rail network
    (94 lines, 1,008 stations, built from MLIT N02 open data) with a
    5-minute penalty per transfer. Times are estimates: timetable-checked
    on audited lines, distance-calibrated elsewhere. Delegates to the
    shared in-process router (src/rail_router.py).

    Args:
        from_station: e.g. "新宿".
        to_station: e.g. "浅草".
    """
    return get_router().route(from_station, to_station)


@mcp.tool()
def estimate_budget(items: list[dict], people: int = 1) -> dict:
    """Sum a travel budget and split it per person.

    Args:
        items: List of {"name": str, "cost_jpy": int} entries (per-person prices).
        people: Number of travelers, >= 1.
    """
    people = max(1, people)
    total_per_person = sum(int(i["cost_jpy"]) for i in items)
    return {
        "items": items,
        "people": people,
        "total_per_person_jpy": total_per_person,
        "total_group_jpy": total_per_person * people,
    }


if __name__ == "__main__":
    mcp.run()
