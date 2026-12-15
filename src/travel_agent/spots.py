"""Spot catalogue: curated tier 1 (data/spots.json) + OSM tier 2
(data/spots_extended.json, curated by tools/curate_tier2.py).

Shared by the MCP tool (local_server.search_spots), the planner and the
web app, so every caller sees the same ranking and the ~9 MB tier-2 file
is parsed once per process.

What the catalogue knows, and what it does not:
- Tier 1 (127 spots): hand-checked price, opening hours and descriptions.
- Tier 2 (OSM): name, location, category (``kind``). Price and hours are
  null -- unknown. Only ``plannable`` tier-2 spots (shrine and temple
  grounds, viewpoints, parks of 1 ha or more) may enter a timed plan,
  where they are scheduled inside an assumed daytime window and labelled
  as unverified.
"""
from __future__ import annotations

import math

from travel_agent import tags as tag_ids
from travel_agent.rail_router import _load, get_router

LIMIT_DEFAULT = 10
LIMIT_MAX = 50
# Window used for plannable tier-2 spots, whose real hours are unknown:
# outdoor grounds that are normally open in daytime. Shown as an
# assumption wherever it is used.
TIER2_ASSUMED_HOURS = (9 * 60, 17 * 60)


def all_spots() -> list[dict]:
    return _all()


_CACHE: list[dict] | None = None


def _all() -> list[dict]:
    global _CACHE
    if _CACHE is None:
        spots = [dict(s, tier=s.get("tier", 1)) for s in _load("spots.json")]
        spots += _load("spots_extended.json")
        _CACHE = spots
    return _CACHE


def distance_km(spot: dict, station: str) -> float | None:
    c = _load("station_coords.json").get(station)
    if not c or "lat" not in spot:
        return None
    dlat = (spot["lat"] - c[1]) * 111.0
    dlon = (spot["lon"] - c[0]) * 111.0 * math.cos(math.radians(c[1]))
    return math.hypot(dlat, dlon)


def walk_m(spot: dict) -> int:
    """Metres from the spot's station to the spot (straight line)."""
    if spot.get("walk_m_from_station") is not None:
        return int(spot["walk_m_from_station"])
    d = distance_km(spot, spot.get("station", ""))
    return int(round(d * 1000)) if d is not None else 0


def _rank(s: dict) -> tuple:
    # Curated first, then spots a plan could use, then the rest.
    return (0 if s["tier"] == 1 else 1 if s.get("plannable") else 2, s.get("name_ja", s["name"]))


def slim(s: dict, near_km: float | None = None) -> dict:
    """The fields an LLM needs to answer about a spot (no long text)."""
    out = {"name_ja": s.get("name_ja", s["name"]), "name_en": s.get("name_en"),
           "name_zh": s["name"], "station": s["station"], "tags": s["tags"],
           "tier": s["tier"], "cost_jpy": s.get("cost_jpy"), "hours": s.get("hours")}
    if s["tier"] == 2:
        out["kind"] = s.get("kind")
        out["plannable"] = bool(s.get("plannable"))
    if near_km is not None:
        out["distance_km"] = round(near_km, 2)
    return out


def search(tag: str = "", area: str = "", near_station: str = "", limit: int = LIMIT_DEFAULT,
           detail: bool = False) -> dict:
    """Matching spots, best first. ``tag`` is a tag id or any label
    (travel_agent.tags); ``near_station`` sorts by distance from that
    station instead; ``detail`` returns full records."""
    try:
        limit = max(1, min(LIMIT_MAX, int(limit)))
    except (TypeError, ValueError):
        limit = LIMIT_DEFAULT
    near = get_router().canonical(near_station) if near_station else None
    if near_station and near is None:
        return {"error": f"station not in network: {near_station}"}
    if tag:
        tag_id = tag_ids.normalize(tag)
        if tag_id is None:
            return {"error": f"unknown tag: {tag}", "tags": sorted(tag_ids.TAGS)}
        tag = tag_id
    hits = [s for s in _all()
            if (not tag or tag in s["tags"]) and (not area or area in (s["area"], s["station"]))]
    if near:
        scored = [(distance_km(s, near), s) for s in hits]
        scored = sorted(((d, s) for d, s in scored if d is not None), key=lambda x: (x[0], _rank(x[1])))
    else:
        scored = [(None, s) for s in sorted(hits, key=_rank)]
    page = scored[:limit]
    spots = [dict(s) if detail else slim(s, d) for d, s in page]
    return {"count": len(hits), "returned": len(spots), "spots": spots}


KNOWN_CAP = 20


def candidates(tags: list[str], start_station: str, tier2_cap: int = 40) -> list[dict]:
    """Planner candidates for any of ``tags``: every matching tier-1 spot,
    the ``tier2_cap`` nearest plannable tier-2 spots to the start station, and
    the KNOWN_CAP nearest widely known ones (an article in another language):
    there are more than 40 temples nearer to 蒲田 than 池上本門寺."""
    want = set(tags)
    tier1, tier2 = [], []
    for s in _all():
        if not want.intersection(s["tags"]):
            continue
        if s["tier"] == 1:
            tier1.append(s)
        elif s.get("plannable"):
            d = distance_km(s, start_station)
            if d is not None:
                tier2.append((d, s["name_ja"], s))
    tier2.sort(key=lambda x: (x[0], x[1]))
    near = [s for _d, _n, s in tier2[:tier2_cap]]
    known = [s for _d, _n, s in tier2[tier2_cap:] if s.get("wiki_langs")]
    return tier1 + near + known[:KNOWN_CAP]
