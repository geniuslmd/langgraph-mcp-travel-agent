"""In-process rail router over the MLIT network.

Extracted from local_server so batch callers (the itinerary planner, the
evaluation harness) can price hundreds of routes without an MCP round-trip
per query — through MCP each call costs ~1 s of session overhead, which made
one plan take ~188 s. In-process, a route costs milliseconds after the
one-time graph build, and results are memoised per process.

The MCP tool in local_server delegates here too, so both paths return the
identical payload.
"""
from __future__ import annotations

import functools
import heapq
import json
import math
import re
import threading
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
TRANSFER_PENALTY_MIN = 5
WALK_LINK_LINE = "徒歩連絡"
WALK_RADIUS_KM = 0.45
# Same-name stations that the network builder split apart because they are
# separate stations (浅草 vs 浅草（つくばエクスプレス）, ~600 m) are still
# walkable; link them up to this distance.
SAME_NAME_WALK_KM = 1.0
_SPLIT_NAME = re.compile(r"^(.+)（[^）]+）$")


@functools.lru_cache(maxsize=None)
def _load_cached(name: str):
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def _load(name: str):
    """Parsed data file, read once per process (callers must not mutate it)."""
    return _load_cached(name)


def _walk_minutes(km: float) -> float:
    return 2.0 + km * 12.5  # 80 m/min + 2 min buffer


def _haversine_km(p1: list[float], p2: list[float]) -> float:
    lon1, lat1 = p1
    lon2, lat2 = p2
    q1, q2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(q1) * math.cos(q2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


class RailRouter:
    def __init__(self) -> None:
        self._graph = self._build_graph()
        self._line_operator = {name: spec.get("operator", "")
                               for name, spec in _load("rail_network_full.json").items()}
        self._cache: dict[tuple[str, str], dict] = {}

    def has_station(self, name: str) -> bool:
        return name in self._graph

    @property
    def stations(self) -> list[str]:
        return sorted(self._graph)

    @staticmethod
    def _build_graph() -> dict[str, list[tuple[str, str, float, float, bool]]]:
        """Adjacency: station -> [(next_station, line, minutes, km, km_official)].

        ``km`` is the official 営業キロ when data/edge_km_official.json has
        it for the edge (``km_official`` True), else geometry kilometres.

        Every edge of every line (branches keep all branches); audited lines
        carry timetable-checked minutes, the rest are distance-calibrated
        estimates. Differently named stations at the same complex are linked
        by walking edges within 0.45 km; same-name stations that are
        separate stations (see tools/build_network.py) within 1 km.
        """
        graph: dict[str, list[tuple[str, str, float, float, bool]]] = {}
        network = _load("rail_network_full.json")
        official = _load("edge_km_official.json")
        for line_name, spec in network.items():
            line_km = official.get(line_name, {})
            for a, b, mins, km in spec["edges"]:
                off = line_km.get(f"{a}|{b}", line_km.get(f"{b}|{a}"))
                exact = off is not None
                km = off if exact else km
                graph.setdefault(a, []).append((b, line_name, mins, km, exact))
                graph.setdefault(b, []).append((a, line_name, mins, km, exact))
        coords = _load("station_coords.json")
        names = sorted(coords)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                d = _haversine_km(coords[a], coords[b])
                if 0 < d <= WALK_RADIUS_KM:
                    graph.setdefault(a, []).append((b, WALK_LINK_LINE, _walk_minutes(d), d, False))
                    graph.setdefault(b, []).append((a, WALK_LINK_LINE, _walk_minutes(d), d, False))
        for a in names:
            m = _SPLIT_NAME.match(a)
            if not m or m.group(1) not in coords:
                continue
            b = m.group(1)
            d = _haversine_km(coords[a], coords[b])
            if WALK_RADIUS_KM < d <= SAME_NAME_WALK_KM:
                graph.setdefault(a, []).append((b, WALK_LINK_LINE, _walk_minutes(d), d, False))
                graph.setdefault(b, []).append((a, WALK_LINK_LINE, _walk_minutes(d), d, False))
        return graph

    def route(self, from_station: str, to_station: str) -> dict:
        key = (from_station, to_station)
        if key in self._cache:
            return self._cache[key]
        result = self._route_uncached(from_station, to_station)
        self._cache[key] = result
        return result

    def _route_uncached(self, from_station: str, to_station: str) -> dict:
        from fares import route_fare

        graph = self._graph
        for s in (from_station, to_station):
            if s not in graph:
                return {"from": from_station, "to": to_station,
                        "error": f"station not in network: {s}"}
        if from_station == to_station:
            # Same keys as a real route, so callers never branch on shape.
            return {"from": from_station, "to": to_station, "legs": [],
                    "transfers": 0, "ride_minutes": 0, "distance_km": 0.0,
                    "fare": route_fare([]), "total_minutes_approx": 0,
                    "note": "Same station — no travel needed."}
        # Dijkstra over (station, line_arrived_on) so transfers can be priced.
        start = (from_station, "")
        dist: dict[tuple[str, str], float] = {start: 0}
        prev: dict[tuple[str, str], tuple[tuple[str, str], str, float, float]] = {}
        line_operator = self._line_operator
        pq: list[tuple[float, tuple[str, str]]] = [(0, start)]
        goal: tuple[str, str] | None = None
        while pq:
            d, state = heapq.heappop(pq)
            if d > dist.get(state, float("inf")):
                continue
            station, line_in = state
            if station == to_station:
                goal = state
                break
            for nxt, line, mins, km, exact in graph[station]:
                cost = mins + (TRANSFER_PENALTY_MIN if line_in and line != line_in else 0)
                ns = (nxt, line)
                if d + cost < dist.get(ns, float("inf")):
                    dist[ns] = d + cost
                    prev[ns] = (state, line, mins, km, exact)
                    heapq.heappush(pq, (d + cost, ns))
        if goal is None:
            return {"from": from_station, "to": to_station,
                    "error": f"no route: {from_station} -> {to_station}"}
        edges: list[tuple[str, str, str, float, float, bool]] = []
        cur = goal
        while cur in prev:
            pstate, line, mins, km, exact = prev[cur]
            edges.append((pstate[0], cur[0], line, mins, km, exact))
            cur = pstate
        edges.reverse()
        legs: list[dict] = []
        for a, b, line, mins, km, exact in edges:
            if legs and legs[-1]["line"] == line:
                legs[-1]["to"] = b
                legs[-1]["stops"] += 1
                legs[-1]["minutes"] += mins
                legs[-1]["km"] += km
                legs[-1]["km_official"] += km if exact else 0.0
            else:
                legs.append({"line": line, "from": a, "to": b, "stops": 1,
                             "minutes": mins, "km": km,
                             "km_official": km if exact else 0.0,
                             "operator": "徒歩" if line == WALK_LINK_LINE
                             else line_operator.get(line, "")})
        ride = sum(e[3] for e in edges)
        transfers = len(legs) - 1
        return {
            "from": from_station,
            "to": to_station,
            "legs": legs,
            "transfers": transfers,
            "ride_minutes": ride,
            "distance_km": round(sum(e[4] for e in edges), 1),
            "fare": route_fare(legs),
            "total_minutes_approx": ride + transfers * TRANSFER_PENALTY_MIN,
            "note": "Times are per-hop averages plus a 5 min/transfer allowance; not a timetable.",
        }


_ROUTER: RailRouter | None = None
_ROUTER_LOCK = threading.Lock()


def get_router() -> RailRouter:
    global _ROUTER
    if _ROUTER is None:
        with _ROUTER_LOCK:  # the web app may first touch it from a worker thread
            if _ROUTER is None:
                _ROUTER = RailRouter()
    return _ROUTER
