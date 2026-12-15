"""Constraint-based day-itinerary planner (LangGraph StateGraph).

This is the part a plain chat agent demo does not have: planning as a
state machine with verifiable constraints.

    fetch_weather -> select_candidates -> order_route -> budget_check -> compose
                                              ^               |
                                              |-- drop most expensive paid spot --|
                                              (while over budget)

- Weather-aware: if today's precipitation probability (get_weather) is
  >= 50%, candidates are narrowed to indoor spots when any match.
- Hours-aware, route-ordered: stops are chosen on a running clock from
  the start time. A spot is eligible only if, after the rail route and
  the walk from the station, it is open on arrival (or opens within
  MAX_WAIT_MIN) and the visit ends before closing.
- Budget-enforced: a spot whose admission alone exceeds the budget is never
  a candidate; while the admissions total still exceeds the budget, the
  most expensive paid spot is dropped and the plan is re-ordered. Free
  spots are never dropped. Fares are reported, not budgeted (see README).
- Rail hops wait for the first trains (05:00).
- Honest about unknowns: tier-2 (OpenStreetMap) spots have no verified
  price or hours. Only "plannable" ones (shrine and temple grounds outside
  paid venues, and free parks of 1 ha or more; see tools/curate_tier2.py)
  are used, inside an assumed 09:00-17:00 window, and are labelled as
  unverified.
- Ranking: an orienteering objective, not thresholds. Each spot is worth
  some minutes of travel (popularity x relevance, with diminishing returns
  for repeats); the plan maximises value minus travel over its stops with
  a beam search, and ends early rather than add a stop worth less than
  the trip to it. The weights were tuned on the dev cases of
  eval/plan_golden.json only.

The planner is deterministic: weather comes from the get_weather tool
(the caller supplies it, MCP or in-process), spots from spots.py and
travel times and fares from the in-process router (rail_router.py).
No LLM decides anything here.

Usage:
    python -m travel_agent.planner --start 新宿 --tags nature --budget 3000 --people 2
    python -m travel_agent.planner --start 上野 --tags art --assume-rain --lang en
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import math
import re
from collections import Counter
from typing import NamedTuple, TypedDict
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph

from travel_agent import spots as catalogue
from travel_agent import tags as tag_ids
from travel_agent.rail_router import get_router

RAIN_PRECIP_THRESHOLD = 50
# Server-side bounds for request values (the web form's min/max attributes
# are only a hint to the browser).
PEOPLE_RANGE = (1, 9)
MAX_SPOTS_RANGE = (1, 6)
BUDGET_RANGE = (0, 1_000_000)
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
DEFAULT_START = "09:30"
TOKYO = ZoneInfo("Asia/Tokyo")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _today() -> dt.date:
    """The plan date when the request names none: today in Tokyo."""
    return dt.datetime.now(TOKYO).date()
# Longest wait for a spot to open that a plan accepts.
MAX_WAIT_MIN = 60
# Ranking: a small orienteering problem (see choose()). Each candidate has
# a value in minutes -- how much travel it is worth -- and a plan scores
#     sum over its stops of  value - travel_cost - WAIT_WEIGHT * wait - VISIT_COST
#     - RETURN_WEIGHT * travel_cost(the ride from the last stop back to the start).
# A stop is added only when that is positive, so a plan ends early instead
# of being padded; the first stop is always the best one reachable. Values
# steer the choice only; the times shown stay real.
# Popularity (minutes): CURATED_VALUE for a tier-1 spot (checked hours and
# price) or OSM_VALUE for an OSM one, and WIKI_VALUE more if that has a
# Wikipedia article; up to FAME_VALUE by how often the Japanese article was read
# in a year (data/wiki_views.json; FAME_VIEWS gives the counts for 0 and for
# full: 浅草寺 87,454, 西新井大師 23,785, a small shrine under 1,000); and up to
# PARK_AREA_VALUE for a park, by its outline area (1 ha -> 0, 100 ha -> full).
# The last two are on log scales. Until 2026-12-15 every tier-1 spot was worth
# the same 70 and a good OSM park 68, so a flagship was one of many equals and
# the shortest trip decided (see docs/ranking.md).
# FAME_VALUE and LOCAL_MIN were chosen with eval/plan_variants.py; the others
# date from an earlier grid search (eval/plan_golden_tuning.md). Both use the
# dev cases of eval/plan_golden.json.
CURATED_VALUE = 40.0
OSM_VALUE = 15.0
WIKI_VALUE = 15.0
FAME_VALUE = 60.0
FAME_VIEWS = (1_000, 100_000)
PARK_AREA_VALUE = 22.5
# Locality: the fame part is divided by 1 + t / LOCAL_MIN for a spot t minutes
# from the start station: half at 30 minutes. Without it a famous sight 20
# minutes off beat a well-known one at the start station (亀戸 + shrine went to
# three shrines in central Tokyo). It and the page views were chosen together
# among declared variants (eval/plan_variants.md).
LOCAL_MIN = 30.0
# Relevance: the value is cut by TAG_POSITION_DISCOUNT for each place the
# requested tag sits down the spot's tag list (サンシャイン水族館 is an
# aquarium first, サンシャインシティ a mall with one).
TAG_POSITION_DISCOUNT = 0.15
# Diminishing returns: of the stops matching the same requested tag, the best
# counts in full, the second REPEAT_DISCOUNT of its value, and so on, in
# whatever order they are visited (it used to go by visiting order, so
# 深大寺 as the day's third temple was worth 28 % less than as the first).
REPEAT_DISCOUNT = 0.85
# Travel cost grows faster than the minutes: a hop of t minutes costs
# t * (1 + t / TRAVEL_SCALE_MIN). Short hops are part of a day out; a long
# one eats the day (and the estimate's error grows with it).
TRAVEL_SCALE_MIN = 60.0
# The way home counts too, at RETURN_WEIGHT: the ride from the last stop
# back to the start station (orienteering with a return to the depot), so
# a plan does not drift away along a chain of sights.
RETURN_WEIGHT = 1.0
# Waiting for a spot to open costs half as much as riding to one.
WAIT_WEIGHT = 0.5
# Fixed cost of a stop (getting in and out, finding the way).
VISIT_COST = 10.0
# Beam search: partial plans kept per step (at most PER_STATION ending at the
# same station, so one cluster of sights does not fill the beam), and best next
# stops tried from each. eval/plan_search_gap.md compares it with an exact solve.
BEAM_WIDTH = 24
PER_STATION = 4
BRANCH = 30
WALK_M_PER_MIN = 80
BUS_WAIT_MIN = 5  # allowance for a bus, as for a change of train
# First trains run from about 05:00; a plan that starts earlier waits for
# them (walking between spots at the same station is not held back).
RAIL_FIRST_MIN = 5 * 60
WALK_DETOUR = 1.3  # street distance / straight line
WALK_HOP_MAX_MIN = 25  # the longest walk offered instead of a train (~1.5 km)


class PlanRequestError(ValueError):
    """A plan request that cannot be planned (unknown station, bad time).

    ``code`` ("station", "time" or "tags") lets a UI show its own message.
    """

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def _clamp(value, lo: int, hi: int, default: int) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def parse_start_time(value: str | None) -> int:
    """'09:30' -> 570 minutes after midnight; PlanRequestError otherwise."""
    m = _HHMM.match((value or "").strip())
    if not m:
        raise PlanRequestError(f"start time must be HH:MM (00:00-23:59), got {value!r}", "time")
    return int(m.group(1)) * 60 + int(m.group(2))


def normalize_request(request: dict) -> dict:
    """Validate and clamp a plan request; raises PlanRequestError.

    Unknown stations and malformed times are errors (planning would
    otherwise silently drop every spot, or crash); numbers are clamped
    to sane bounds.
    """
    req = dict(request)
    raw = str(req.get("start_station", "")).strip()
    start = get_router().canonical(raw)
    if start is None:
        raise PlanRequestError(f"station not in network: {raw!r}", "station")
    req["start_station"] = start
    raw_tags = [t for t in (req.get("tags") or []) if isinstance(t, str) and t.strip()]
    if not raw_tags:
        raise PlanRequestError("at least one interest tag is required", "tags")
    tags = [tag_ids.normalize(t) for t in raw_tags]
    unknown = [t for t, i in zip(raw_tags, tags) if i is None]
    if unknown:
        raise PlanRequestError(f"unknown interest tag(s): {unknown}", "tags")
    req["tags"] = list(dict.fromkeys(tags))
    req["people"] = _clamp(req.get("people", 1), *PEOPLE_RANGE, default=1)
    req["max_spots"] = _clamp(req.get("max_spots", 3), *MAX_SPOTS_RANGE, default=3)
    req["budget_jpy"] = _clamp(req.get("budget_jpy", 3000), *BUDGET_RANGE, default=3000)
    if "start_time" in req:
        minutes = parse_start_time(req["start_time"])
        req["start_time"] = f"{minutes // 60:02d}:{minutes % 60:02d}"
    if req.get("date"):
        try:
            req["date"] = dt.date.fromisoformat(str(req["date"]).strip()).isoformat()
        except ValueError:
            raise PlanRequestError(f"date must be YYYY-MM-DD, got {req['date']!r}", "time") from None
    else:
        req["date"] = _today().isoformat()
    req["lang"] = req.get("lang") if req.get("lang") in ("ja", "en") else "ja"
    return req


class PlanState(TypedDict, total=False):
    start_station: str
    date: str
    tags: list[str]
    budget_jpy: int
    people: int
    max_spots: int
    start_time: str
    lang: str
    assume_rain: bool | None
    rainy: bool
    weather_note: str
    weather_source: str  # "forced", "forecast" or "unavailable"
    precip_pct: int
    candidates: list[dict]
    excluded: list[str]
    selected: list[dict]
    legs: list[dict]
    total_cost_jpy: int
    unpriced: list[dict]
    dropped: list[dict]
    itinerary: str
    empty_reason: dict | None


def _parse_hours(hours: str | None) -> tuple[int, int] | None:
    """'9:30-17:30' -> (570, 1050) minutes after midnight. '0:00-24:00' -> (0, 1440).

    Returns None for anything else (unknown or free-text hours), so callers
    can leave the spot out instead of crashing on it.
    """
    m = _HOURS.match(hours or "")
    if not m:
        return None
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    start, end = h1 * 60 + m1, h2 * 60 + m2
    if m1 > 59 or m2 > 59 or end > 24 * 60 or start >= end:
        return None
    return start, end


_HOURS = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def spot_hours(spot: dict, day: dt.date | None = None) -> tuple[int, int] | None:
    """Opening window used for scheduling on ``day``, or None if the spot is
    closed then or cannot be scheduled.

    Tier-1 spots may carry ``closed_days`` (weekday codes), ``closed_periods``
    ([from, to] ISO dates, inclusive), ``hours_by_month`` (seasonal hours)
    and ``hours_by_day`` (e.g. late Fridays); without ``day`` only the base
    ``hours`` apply. Public holidays are not modelled (a Monday-closed museum
    that opens on a holiday Monday is treated as closed).
    """
    if spot.get("tier") == 2:
        return catalogue.TIER2_ASSUMED_HOURS if spot.get("plannable") else None
    hours = spot.get("hours")
    if day is not None:
        weekday = WEEKDAYS[day.weekday()]
        if weekday in (spot.get("closed_days") or []):
            return None
        iso = day.isoformat()
        if any(a <= iso <= b for a, b in spot.get("closed_periods") or []):
            return None
        for season in spot.get("hours_by_month") or []:
            if day.month in season["months"]:
                hours = season["hours"]
        hours = (spot.get("hours_by_day") or {}).get(weekday, hours)
    return _parse_hours(hours)


def latest_start(spot: dict, hours: tuple[int, int]) -> int:
    """Latest minute a visit may start: before closing minus the stay, and
    no later than the last entry when the spot has one."""
    latest = hours[1] - int(spot.get("stay_min", 60))
    m = _HHMM.match(spot.get("last_entry") or "")
    if m:
        latest = min(latest, int(m.group(1)) * 60 + int(m.group(2)))
    return latest


def visit_cost(spot: dict, start: int) -> int | None:
    """Per-person admission for a visit starting at ``start`` (minutes),
    honouring time-of-day prices (``cost_jpy_from``); None if unknown."""
    cost = spot.get("cost_jpy")
    for hhmm, later in sorted((spot.get("cost_jpy_from") or {}).items(),
                              key=lambda kv: parse_start_time(kv[0])):
        if start >= parse_start_time(hhmm):
            cost = later
    return cost


def _fmt(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _walk_min(metres: float) -> int:
    return math.ceil(metres * WALK_DETOUR / WALK_M_PER_MIN) if metres > 0 else 0


def _takes_bus(spot: dict) -> bool:
    """Whether the official bus from the station beats the walk."""
    bus = spot.get("bus")
    return bool(bus) and BUS_WAIT_MIN + bus["ride_min"] + bus["walk_min"] < _walk_min(catalogue.walk_m(spot))


def _access_min(spot: dict) -> int:
    """Minutes between the spot and its station: on foot, or by the bus its
    official site names when that is quicker (深大寺, 江戸東京たてもの園)."""
    if _takes_bus(spot):
        return BUS_WAIT_MIN + spot["bus"]["ride_min"] + spot["bus"]["walk_min"]
    return _walk_min(catalogue.walk_m(spot))


def _spot_gap_m(a: dict, b: dict) -> float:
    dlat = (a["lat"] - b["lat"]) * 111_000
    dlon = (a["lon"] - b["lon"]) * 111_000 * math.cos(math.radians(a["lat"]))
    return math.hypot(dlat, dlon)


def _key(spot: dict) -> str:
    return f"{spot['name']}@{spot['station']}"


def _spot_ref(spot: dict, reason: str) -> dict:
    return {"name": spot["name"], "name_ja": spot.get("name_ja", spot["name"]),
            "name_en": spot.get("name_en") or spot.get("name_ja", spot["name"]), "reason": reason}


def _direct_walk(prev_spot: dict | None, station: str, spot: dict) -> int | None:
    """Minutes to walk there all the way, from the previous spot or the start
    station; None beyond WALK_HOP_MAX_MIN. 森美術館 and 国立新美術館 have
    different stations but are a 12-minute walk apart."""
    if prev_spot is not None:
        if abs(prev_spot["lat"] - spot["lat"]) > 0.02 or abs(prev_spot["lon"] - spot["lon"]) > 0.02:
            return None  # over 1.8 km: no need to measure
        metres = _spot_gap_m(prev_spot, spot)
    elif station == spot["station"]:
        metres = catalogue.walk_m(spot)
    else:
        km = catalogue.distance_km(spot, station)
        if km is None:
            return None
        metres = km * 1000
    minutes = _walk_min(metres)
    return minutes if minutes <= WALK_HOP_MAX_MIN else None


def _hop_minutes(prev_spot: dict | None, station: str, spot: dict, reach: dict[str, float],
                 access: float | None = None, leave: float | None = None) -> float | None:
    """Approximate minutes from the previous spot (or the start station) to
    ``spot``: walk to the station, ride, walk to the spot -- or walk all the
    way where that is no slower. Spots at one station are always walked.
    ``access`` / ``leave``: _access_min of the spot and the previous one, if
    the caller has them."""
    walk = _direct_walk(prev_spot, station, spot)
    if prev_spot is not None and prev_spot["station"] == spot["station"]:
        return walk if walk is not None else _walk_min(_spot_gap_m(prev_spot, spot))
    ride = reach.get(spot["station"])
    if ride is None:
        return walk
    if leave is None:
        leave = _access_min(prev_spot) if prev_spot else 0
    by_train = leave + ride + (_access_min(spot) if access is None else access)
    return by_train if walk is None else min(walk, by_train)


def _full_hop(prev_spot: dict | None, station: str, spot: dict) -> tuple[int, dict | None, int]:
    """(minutes, route payload or None, walk minutes) for the chosen hop."""
    if prev_spot is not None and prev_spot["station"] == spot["station"]:
        walk = _walk_min(_spot_gap_m(prev_spot, spot))
        return walk, None, walk
    route = get_router().route(station, spot["station"])
    access = (_access_min(prev_spot) if prev_spot else 0) + _access_min(spot)
    walk = _direct_walk(prev_spot, station, spot)
    if walk is not None and station != spot["station"] and (
            "error" in route or walk <= round(route["total_minutes_approx"]) + access):
        return walk, None, walk
    return int(round(route["total_minutes_approx"])) + access, route, access


def _depart(clock: int, station: str, spot: dict) -> int:
    """When the hop to ``spot`` can leave: rail hops wait for the first train."""
    return clock if spot["station"] == station else max(clock, RAIL_FIRST_MIN)


def quality(spot: dict) -> str:
    """"tier1", "wikipedia" or "other": how the plan labels a spot's source."""
    if spot.get("tier", 1) == 1:
        return "tier1"
    return "wikipedia" if spot.get("desc_source") == "Wikipedia" else "other"


def fame(spot: dict) -> float:
    """0-1: how well known the spot is, by the yearly reads of its Japanese
    Wikipedia article (log scale between the two FAME_VIEWS)."""
    none, full = FAME_VIEWS
    views = min(max(spot.get("wiki_views") or 0, none), full)
    return math.log(views / none) / math.log(full / none)


def popularity(spot: dict, from_start: float = 0.0) -> float:
    """How many minutes of travel a visit is worth (see CURATED_VALUE) to
    someone ``from_start`` minutes away."""
    out = CURATED_VALUE if spot.get("tier", 1) == 1 else OSM_VALUE
    if spot.get("tier", 1) != 1 and quality(spot) == "wikipedia":
        out += WIKI_VALUE
    out += FAME_VALUE * fame(spot) / (1 + from_start / LOCAL_MIN)
    if spot.get("park_m2"):
        out += PARK_AREA_VALUE * min(max(math.log10(spot["park_m2"] / 10_000) / 2, 0.0), 1.0)
    return out


def matched_tag(spot: dict, tags: list[str]) -> tuple[int, str]:
    """(position in the spot's tag list, tag) of the first requested tag it has."""
    for i, t in enumerate(spot.get("tags", [])):
        if t in tags:
            return i, t
    return len(spot.get("tags", [])), ""


def worth(spot: dict, tags: list[str], from_start: float = 0.0) -> tuple[str, float]:
    """(matched tag, popularity x relevance) for a request for ``tags``."""
    pos, tag = matched_tag(spot, tags)
    return tag, popularity(spot, from_start) * max(1.0 - TAG_POSITION_DISCOUNT * pos, 0.0)


def _set_value(worths: list[tuple[str, float]]) -> float:
    by_tag: dict[str, list[float]] = {}
    for tag, v in worths:
        by_tag.setdefault(tag, []).append(v)
    return sum(v * REPEAT_DISCOUNT ** i for vs in by_tag.values() for i, v in enumerate(sorted(vs, reverse=True)))


def visits_value(spots: list[dict], tags: list[str]) -> float:
    """Value of a set of visits: per matched tag, the best counts in full,
    the next REPEAT_DISCOUNT of its value, and so on. It depends on which
    spots are in the plan, not on their order: a flagship visited last is
    still the one that counts in full."""
    return _set_value([worth(s, tags) for s in spots])


def value(spot: dict, tags: list[str], selected: list[dict]) -> float:
    """What ``spot`` adds to the value of the visits ``selected``."""
    return visits_value([*selected, spot], tags) - visits_value(selected, tags)


def gain(spot: dict, tags: list[str], selected: list[dict], travel: float, wait: float) -> float:
    """What adding the stop adds to the plan's score."""
    return value(spot, tags, selected) - hop_cost(travel, wait)


def hop_cost(travel: float, wait: float) -> float:
    return travel_cost(travel) + WAIT_WEIGHT * wait + VISIT_COST


def travel_cost(minutes: float) -> float:
    return minutes * (1 + minutes / TRAVEL_SCALE_MIN)


class _Stop(NamedTuple):
    """A candidate with what does not depend on the plan, computed once."""
    spot: dict
    key: str
    opens: int
    latest: int
    worth: tuple[str, float]
    access: int


def _stops(state: PlanState, remaining: list[dict], day) -> list[_Stop]:
    """The candidates open on ``day``."""
    start = state["start_station"]
    reach = get_router().minutes_from(start)
    return [_Stop(s, _key(s), hours[0], latest_start(s, hours),
                  worth(s, state["tags"], _hop_minutes(None, start, s, reach) or 0.0), _access_min(s))
            for s in remaining if (hours := spot_hours(s, day))]


def _options(plan: dict, stops: list[_Stop], router, branch: int | None = None) -> list[tuple]:
    """Feasible next stops from a partial plan, best gain first (the first
    ``branch``, or all)."""
    reach = router.minutes_from(plan["station"])
    base = _set_value(plan["worths"])
    leave = _access_min(plan["prev"]) if plan["prev"] else 0
    adds: dict[tuple[str, float], float] = {}  # many stops are worth the same
    out = []
    for stop in stops:
        if stop.key in plan["keys"]:
            continue
        mins = _hop_minutes(plan["prev"], plan["station"], stop.spot, reach, stop.access, leave)
        if mins is None:
            continue
        arrive = _depart(plan["clock"], plan["station"], stop.spot) + mins
        start = max(arrive, stop.opens)
        if start - arrive > MAX_WAIT_MIN or start > stop.latest:
            continue
        if stop.worth not in adds:
            adds[stop.worth] = _set_value([*plan["worths"], stop.worth]) - base
        g = adds[stop.worth] - hop_cost(mins, start - arrive)
        if plan["selected"] and g <= 0:
            continue
        out.append((-g, stop, start))
    out.sort(key=lambda x: (x[0], x[1].key))
    return out[:branch]


def _start_plan(state: PlanState, clock: int) -> dict:
    return {"score": 0.0, "selected": [], "keys": frozenset(), "clock": clock,
            "station": state["start_station"], "prev": None, "worths": []}


def _extend(plan: dict, neg_gain: float, stop: _Stop, begin: int) -> dict:
    spot = stop.spot
    return {"score": plan["score"] - neg_gain, "selected": [*plan["selected"], spot],
            "worths": [*plan["worths"], stop.worth],
            "keys": plan["keys"] | {stop.key}, "station": spot["station"], "prev": spot,
            "clock": begin + int(spot.get("stay_min", 60))}


def choose(state: PlanState, remaining: list[dict], clock: int, day) -> list[dict]:
    """The stops that maximise the plan score (beam search over sequences,
    on the planner's one-search travel estimates)."""
    router = get_router()
    home = router.minutes_from(state["start_station"])

    def total(plan: dict) -> float:
        back = home.get(plan["station"], 0.0)
        return plan["score"] - RETURN_WEIGHT * travel_cost(back)

    stops = _stops(state, remaining, day)
    beam, best = [_start_plan(state, clock)], None
    for _depth in range(state["max_spots"]):
        grown = []
        for plan in beam:
            for neg_gain, stop, begin in _options(plan, stops, router, BRANCH):
                nxt = _extend(plan, neg_gain, stop, begin)
                nxt["total"] = total(nxt)
                grown.append(nxt)
        if not grown:
            break
        grown.sort(key=lambda p: (-p["total"], [_key(s) for s in p["selected"]]))
        beam, ends = [], Counter()
        for plan in grown:
            if len(beam) < BEAM_WIDTH and ends[plan["station"]] < PER_STATION:
                ends[plan["station"]] += 1
                beam.append(plan)
        if best is None or beam[0]["total"] > best["total"]:
            best = beam[0]
    return best["selected"] if best else []


def schedule(state: PlanState) -> PlanState:
    """Hours-aware selection on a running clock (see choose()), then each
    hop routed in full; a stop that no longer fits is left out."""
    excluded = set(state.get("excluded", []))
    remaining = [s for s in state["candidates"] if _key(s) not in excluded]
    clock = parse_start_time(state["start_time"])
    day = dt.date.fromisoformat(state["date"]) if state.get("date") else None
    station, prev_spot = state["start_station"], None
    selected: list[dict] = []
    legs: list[dict] = []
    for spot in choose(state, remaining, clock, day):
        hours = spot_hours(spot, day)
        travel, route, walk = _full_hop(prev_spot, station, spot)
        if route is not None and "error" in route:
            continue
        arrive = _depart(clock, station, spot) + travel
        start = max(arrive, hours[0])
        end = start + int(spot.get("stay_min", 60))
        if start - arrive > MAX_WAIT_MIN or start > latest_start(spot, hours):
            continue
        selected.append(spot)
        legs.append({"from": station, "to_station": spot["station"], "spot": spot["name"],
                     "minutes": travel, "walk_min": walk, "route": route,
                     "arrive": arrive, "wait": start - arrive, "start": start, "end": end})
        clock, station, prev_spot = end, spot["station"], spot
    return {"selected": selected, "legs": legs}


def _cheapest(spot: dict) -> int:
    prices = [spot.get("cost_jpy") or 0, *(spot.get("cost_jpy_from") or {}).values()]
    return min(prices)


def budget_cost(spot: dict, start: int) -> int | None:
    """What a visit counts against the budget: the highest price where the
    price is a range (cost_jpy_max), else visit_cost; None if unknown."""
    cost = visit_cost(spot, start)
    if cost is None:
        return None
    return max(cost, spot.get("cost_jpy_max") or 0)


def _admissions(selected: list[dict], legs: list[dict], people: int) -> int:
    """Known admissions only; unknown prices are listed by _unpriced."""
    return sum(budget_cost(s, leg["start"]) or 0 for s, leg in zip(selected, legs)) * people


def _unpriced(selected: list[dict], legs: list[dict]) -> list[dict]:
    """Curated spots whose admission is not one known price (it depends on
    the exhibition): not free, so not counted as ¥0 but listed as unknown.
    OSM spots are labelled unverified on their own (shrine and park
    grounds, normally free)."""
    return [s for s, leg in zip(selected, legs) if s.get("tier", 1) == 1 and budget_cost(s, leg["start"]) is None]


async def _fetch_weather(state: PlanState, config) -> PlanState:
    if state.get("assume_rain") is not None:
        rainy = bool(state["assume_rain"])
        return {"rainy": rainy, "weather_source": "forced",
                "weather_note": f"rain assumption forced by caller: rainy={rainy}"}
    # Contract: get_weather returns {"forecast": [{"date", "temp_max_c",
    # "temp_min_c", "precip_prob_max_pct"}]} or {"error": ...}. Best effort:
    # any failure means "assume no rain", never a failed plan.
    tools = config["configurable"]["tools"]
    try:
        out = await tools["get_weather"].ainvoke({"city": "Tokyo", "days": 1})
        payload = _payload(out)
    except Exception as exc:  # noqa: BLE001 — network/tool failure
        return {"rainy": False, "weather_source": "unavailable",
                "weather_note": f"weather unavailable ({type(exc).__name__}); assuming no rain"}
    if "error" in payload or not payload.get("forecast"):
        reason = payload.get("error", "empty forecast")
        return {"rainy": False, "weather_source": "unavailable",
                "weather_note": f"weather unavailable ({reason}); assuming no rain"}
    today = payload["forecast"][0]
    precip = today.get("precip_prob_max_pct")
    if precip is None:
        return {"rainy": False, "weather_source": "unavailable",
                "weather_note": f"{today.get('date', '?')}: no precipitation forecast; assuming no rain"}
    rainy = precip >= RAIN_PRECIP_THRESHOLD
    return {"rainy": rainy, "weather_source": "forecast", "precip_pct": precip,
            "weather_note": f"{today.get('date', '?')}: precip {precip}% -> {'rain mode' if rainy else 'normal mode'}"}


async def _select_candidates(state: PlanState) -> PlanState:
    # A spot whose admission alone exceeds the budget can never be in the
    # plan; leave it out up front rather than schedule it and drop it.
    budget, people = state["budget_jpy"], state["people"]
    candidates = [s for s in catalogue.candidates(state["tags"], state["start_station"])
                  if _cheapest(s) * people <= budget]
    if budget == 0:
        # Free only: a curated spot priced per exhibition is not free.
        candidates = [s for s in candidates if s.get("tier", 1) == 2 or s.get("cost_jpy") is not None]
    if state["rainy"]:
        indoor = [s for s in candidates if "indoor" in s.get("tags", [])]
        if indoor:
            candidates = indoor
    return {"candidates": candidates, "excluded": [], "dropped": []}


async def _order_route(state: PlanState) -> PlanState:
    # Route searches are CPU-bound: keep them off the event loop.
    return await asyncio.to_thread(schedule, state)


async def _budget_check(state: PlanState) -> PlanState:
    total = _admissions(state["selected"], state["legs"], state["people"])
    result: PlanState = {"total_cost_jpy": total,
                         "unpriced": [_spot_ref(s, "price") for s in _unpriced(state["selected"], state["legs"])]}
    paid = [(budget_cost(s, leg["start"]) or 0, _key(s), s)
            for s, leg in zip(state["selected"], state["legs"])]
    paid = [p for p in paid if p[0] > 0]
    if total > state["budget_jpy"] and paid:
        worst = max(paid, key=lambda p: (p[0], p[1]))[2]
        result["excluded"] = state.get("excluded", []) + [_key(worst)]
        result["dropped"] = state.get("dropped", []) + [_spot_ref(worst, "budget")]
    return result


def _after_budget(state: PlanState) -> str:
    over = state["total_cost_jpy"] > state["budget_jpy"]
    if over and any(budget_cost(s, leg["start"]) for s, leg in zip(state["selected"], state["legs"])):
        return "order_route"
    return "compose"


# Why a plan is empty: one clause per reason, in this order.
EMPTY_REASONS = ("closed", "over_budget", "price_unknown", "outdoor", "hours", "unreachable")
EMPTY_TEXT = {
    "ja": {"intro": "条件に合う行程が組めませんでした。", "none": "この興味に合う場所が登録されていません。",
           "closed": "{date}（{weekday}）は休み: {n} 件（{names}）",
           "over_budget": "予算 ¥{budget} を超える: {n} 件（{names}）",
           "price_unknown": "料金が展覧会ごとで、無料と確認できない: {n} 件（{names}）",
           "outdoor": "雨のため屋外は対象外: {n} 件（{names}）",
           "hours": "{time} 発では開場時間に間に合わない、または開場待ちが 60 分を超える: {n} 件（{names}）",
           "unreachable": "電車で行けない: {n} 件（{names}）",
           "weekdays": "月火水木金土日", "more": "など", "sep": "、", "join": "。", "end": "。"},
    "zh": {"intro": "没有可行的行程。", "none": "没有收录符合该兴趣的地点。",
           "closed": "{date}（周{weekday}）休息：{n} 处（{names}）",
           "over_budget": "超出预算 ¥{budget}：{n} 处（{names}）",
           "price_unknown": "票价因展览而异，无法确认免费：{n} 处（{names}）",
           "outdoor": "下雨，不安排室外：{n} 处（{names}）",
           "hours": "{time} 出发赶不上开放时间，或等开门超过 60 分钟：{n} 处（{names}）",
           "unreachable": "乘电车无法到达：{n} 处（{names}）",
           "weekdays": "一二三四五六日", "more": "等", "sep": "、", "join": "。", "end": "。"},
    "en": {"intro": "No itinerary fits.", "none": "No spot in the catalogue matches this interest.",
           "closed": "closed on {date} ({weekday}): {n} ({names})",
           "over_budget": "over the ¥{budget} budget: {n} ({names})",
           "price_unknown": "priced per exhibition, so not known to be free: {n} ({names})",
           "outdoor": "outdoors, left out for rain: {n} ({names})",
           "hours": "not open in time from a {time} start, or more than 60 min to wait: {n} ({names})",
           "unreachable": "not reachable by train: {n} ({names})",
           "weekdays": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
           "more": ", ...", "sep": ", ", "join": "; ", "end": "."},
}
EMPTY_NAMES = 3  # nearest examples named per reason


def empty_reason(state: PlanState) -> dict:
    """Why no spot could be planned: every spot that matches the tags, sorted
    by the first condition it fails, nearest first. ``text`` has the
    sentence in each UI language."""
    day = dt.date.fromisoformat(state["date"])
    start, clock, people = state["start_station"], parse_start_time(state["start_time"]), state["people"]
    reach = get_router().minutes_from(start)
    kept = {_key(s) for s in state["candidates"]}
    failed: dict[str, list[dict]] = {code: [] for code in EMPTY_REASONS}
    pool = catalogue.candidates(state["tags"], start)
    for spot in sorted(pool, key=lambda s: (catalogue.distance_km(s, start) or 0.0, _key(s))):
        hours = spot_hours(spot, day)
        price_unknown = spot.get("tier", 1) == 1 and spot.get("cost_jpy") is None
        if hours is None:
            code = "closed"
        elif max(_cheapest(spot), spot.get("cost_jpy_max") or 0) * people > state["budget_jpy"]:
            code = "over_budget"
        elif state["budget_jpy"] == 0 and price_unknown:
            code = "price_unknown"
        elif _key(spot) not in kept:
            code = "outdoor"
        else:
            code = "unreachable" if _hop_minutes(None, start, spot, reach) is None else "hours"
        failed[code].append(spot)
    reasons = [{"code": c, "count": len(v),
                "examples": [{k: ref[k] for k in ("name", "name_ja", "name_en")}
                             for ref in (_spot_ref(s, c) for s in v[:EMPTY_NAMES])]}
               for c, v in failed.items() if v]
    return {"reasons": reasons, "text": {lang: _empty_text(state, reasons, lang, day, clock) for lang in EMPTY_TEXT}}


def _empty_text(state: PlanState, reasons: list[dict], lang: str, day: dt.date, clock: int) -> str:
    t = EMPTY_TEXT[lang]
    if not reasons:
        return t["intro"] + (" " if lang == "en" else "") + t["none"]
    name = {"ja": "name_ja", "zh": "name", "en": "name_en"}[lang]
    parts = []
    for x in reasons:
        names = t["sep"].join(e[name] for e in x["examples"]) + (t["more"] if x["count"] > len(x["examples"]) else "")
        parts.append(t[x["code"]].format(date=day.isoformat(), weekday=t["weekdays"][day.weekday()], n=x["count"],
                                         names=names, budget=state["budget_jpy"], time=_fmt(clock)))
    body = t["join"].join(parts)
    return (f"{t['intro']} {body[0].upper()}{body[1:]}" if lang == "en" else t["intro"] + body) + t["end"]


TEXT = {
    "ja": {"title": "日帰りプラン（{start} 発 {time}、{people} 人）", "drop": "予算超過のため除外: {names}",
           "leg": "{i}. {arrive} {name}（{station}駅、移動 {travel} 分{bus}{wait}）滞在 {visit}、入場料 {cost}",
           "wait": "、開場待ち {n} 分", "bus": "、{to}までバス・運賃別",
           "free": "無料", "unknown": "未確認（屋外・時間は 9-17 時と想定）",
           "by_show": "展覧会ごとに異なる",
           "per": "¥{n}/人",
           "total": "合計: 移動 {move} 分、入場料 ¥{cost}{unpriced}（予算 ¥{budget}）、交通費 約 ¥{fare}{partial}",
           "unpriced": " ＋ 料金未定 {n} 件（{names}）",
           "range": "¥{low}–{high}/人",
           "partial": "（一部未定価の区間あり）"},
    "en": {"title": "Day plan (from {start} at {time}, {people} {persons})",
           "drop": "Dropped to meet the budget: {names}",
           "leg": "{i}. {arrive} {name} ({station} stn, {travel} min{bus}{wait}), visit {visit}, admission {cost}",
           "wait": ", wait {n} min for opening", "bus": ", bus to {to}, fare extra", "free": "free",
           "unknown": "unverified (outdoor; 9:00-17:00 assumed)", "by_show": "depends on the exhibition",
           "per": "¥{n} pp",
           "total": ("Total: {move} min travel, admissions ¥{cost}{unpriced} (budget ¥{budget}), "
                     "fares about ¥{fare}{partial}"),
           "unpriced": " + {n} not priced ({names})", "range": "¥{low}-{high} pp",
           "partial": " (some legs unpriced)"},
}


async def _compose(state: PlanState) -> PlanState:
    lang = state.get("lang") if state.get("lang") in TEXT else "ja"
    t = TEXT[lang]
    name_key = "name_ja" if lang == "ja" else "name_en"
    lines = [t["title"].format(start=state["start_station"], time=state["start_time"], people=state["people"],
                             persons="person" if state["people"] == 1 else "people"),
             state["weather_note"]]
    if state.get("dropped"):
        lines.append(t["drop"].format(names=", ".join(d[name_key] for d in state["dropped"])))
    move = fare = 0
    fare_complete = True
    for i, (leg, spot) in enumerate(zip(state["legs"], state["selected"]), 1):
        move += leg["minutes"]
        f = (leg["route"] or {}).get("fare") or {}
        fare += f.get("fare_ic_jpy") or 0
        fare_complete = fare_complete and (leg["route"] is None or bool(f.get("complete")))
        price = visit_cost(spot, leg["start"])
        if price is None:
            cost = t["unknown"] if spot.get("tier") == 2 else t["by_show"]
        elif spot.get("cost_jpy_max"):
            cost = t["range"].format(low=price, high=spot["cost_jpy_max"])
        else:
            cost = t["free"] if price == 0 else t["per"].format(n=price)
        lines.append(t["leg"].format(
            i=i, arrive=_fmt(leg["arrive"]), name=spot.get(name_key) or spot["name"],
            station=leg["to_station"], travel=leg["minutes"],
            bus=t["bus"].format(to=spot["bus"]["to"]) if leg["route"] and _takes_bus(spot) else "",
            wait=t["wait"].format(n=leg["wait"]) if leg["wait"] else "",
            visit=f"{_fmt(leg['start'])}-{_fmt(leg['end'])}", cost=cost))
    empty = None if state["legs"] else empty_reason(state)
    if empty:
        lines.append(empty["text"][lang])
    unpriced = state.get("unpriced") or []
    lines.append(t["total"].format(
        move=move, cost=state["total_cost_jpy"], budget=state["budget_jpy"],
        unpriced=t["unpriced"].format(n=len(unpriced), names=", ".join(d[name_key] for d in unpriced))
        if unpriced else "",
        fare=fare * state["people"], partial="" if fare_complete else t["partial"]))
    return {"itinerary": "\n".join(lines), "empty_reason": empty}


def _compile():
    graph = StateGraph(PlanState)
    graph.add_node("fetch_weather", _fetch_weather)
    graph.add_node("select_candidates", _select_candidates)
    graph.add_node("order_route", _order_route)
    graph.add_node("budget_check", _budget_check)
    graph.add_node("compose", _compose)
    graph.add_edge(START, "fetch_weather")
    graph.add_edge("fetch_weather", "select_candidates")
    graph.add_edge("select_candidates", "order_route")
    graph.add_edge("order_route", "budget_check")
    graph.add_conditional_edges("budget_check", _after_budget,
                                {"order_route": "order_route", "compose": "compose"})
    graph.add_edge("compose", END)
    return graph.compile()


_GRAPH = _compile()  # compiled once per process; state lives only in each call


def _payload(out) -> dict:
    """A tool result as a dict: in-process tools return one, MCP tools text."""
    if isinstance(out, dict):
        return out
    text = out[0]["text"] if isinstance(out, list) else str(out)
    return json.loads(text[text.index("{"):])


async def build_plan(tools: dict, request: dict) -> dict:
    """Run the planning graph once and return the final state.

    ``tools`` needs "get_weather" (an MCP tool or anything with the same
    ``ainvoke``) unless ``assume_rain`` is set. Raises PlanRequestError for
    a request that cannot be planned.
    """
    request = normalize_request(dict({"start_time": DEFAULT_START}, **request))
    return await _GRAPH.ainvoke(request, config={"configurable": {"tools": tools}})


def description(spot: dict, lang: str) -> tuple[str, str]:
    """(text, language of the text) to show for ``lang``.

    Wikipedia descriptions exist in the article's language only (ja for
    most, en for some); rather than a link with no text beside it, show the
    text that exists, in its own language, with its source.
    """
    text = (spot.get(f"desc_{lang}") or "").strip()
    if text or spot.get("desc_source") != "Wikipedia":
        return text, lang
    for other in ("ja", "en", "zh"):
        if (spot.get(f"desc_{other}") or "").strip():
            return spot[f"desc_{other}"].strip(), other
    return "", lang


async def build_timed_plan(tools: dict, request: dict) -> dict:
    """build_plan plus a flat timeline for display."""
    final = await build_plan(tools, request)
    timeline = []
    fare_total, fare_complete = 0, True
    for leg, spot, prev in zip(final["legs"], final["selected"], [None, *final["selected"]]):
        f = (leg["route"] or {}).get("fare") or {}
        if leg["route"] is not None:
            fare_total += f.get("fare_ic_jpy") or 0
            fare_complete = fare_complete and bool(f.get("complete"))
        timeline.append({
            "name": spot["name"],
            "name_ja": spot.get("name_ja", spot["name"]),
            "name_en": spot.get("name_en") or spot.get("name_ja", spot["name"]),
            "desc_zh": spot.get("desc_zh", ""), "desc_ja": spot.get("desc_ja", ""),
            "desc_en": spot.get("desc_en", ""),
            "desc_source": spot.get("desc_source", ""), "desc_url": spot.get("desc_url", ""),
            # What to show per UI language: (text, its language).
            "desc_shown": {lang: description(spot, lang) for lang in ("ja", "zh", "en")},
            "station": spot["station"], "tier": spot.get("tier", 1),
            "travel_min": leg["minutes"], "walk_min": leg["walk_min"],
            "route_lines": [x["line"] for x in (leg["route"] or {}).get("legs", [])],
            # 営業キロ of the rail part; "estimated" when a hop has no published figure.
            "distance_km": (leg["route"] or {}).get("distance_km"),
            "distance_estimated": bool((leg["route"] or {}).get("distance_estimated")),
            # Buses this move uses (to or from the spot): stop name, and a
            # fare that is not in fare_jpy.
            "bus": [s["bus"]["to"] for s in (prev, spot) if s and leg["route"] and _takes_bus(s)],
            # Rail fare of this move per person (IC); None when part of it is
            # unpriced, 0 on foot.
            "fare_jpy": (f.get("fare_ic_jpy") if f.get("complete") else None) if leg["route"] else 0,
            "arrive": _fmt(leg["arrive"]), "wait_min": leg["wait"],
            "visit": f"{_fmt(leg['start'])}-{_fmt(leg['end'])}",
            "cost_jpy": visit_cost(spot, leg["start"]),
            "cost_jpy_max": spot.get("cost_jpy_max"),
            "price_note": spot.get("price_note") or {},
            "hours_verified": spot.get("tier", 1) == 1,
            "reservation_required": bool(spot.get("reservation_required")),
        })
    people = final["people"]
    request = {k: final[k] for k in ("start_station", "tags", "budget_jpy", "people",
                                      "max_spots", "start_time", "date") if k in final}
    return {"timeline": timeline, "dropped": final.get("dropped", []),
            "total_travel_min": sum(t["travel_min"] for t in timeline),
            "total_cost_jpy": final["total_cost_jpy"],
            # Curated spots priced per exhibition: not in the total, not free.
            "unpriced": final.get("unpriced", []),
            "fare_total_jpy": fare_total * people, "fare_complete": fare_complete,
            # Why there is no stop at all (None when there is one).
            "empty_reason": final.get("empty_reason"),
            "weather": {"rainy": final.get("rainy", False), "source": final.get("weather_source", "unavailable"),
                        "precip_pct": final.get("precip_pct")},
            "text": final["itinerary"], "base_plan": final, "request": request}


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Constraint-based Tokyo day-itinerary planner")
    parser.add_argument("--start", default="新宿")
    parser.add_argument("--tags", default="nature", help="comma-separated tag ids or labels")
    parser.add_argument("--budget", type=int, default=3000)
    parser.add_argument("--people", type=int, default=1)
    parser.add_argument("--max-spots", type=int, default=3)
    parser.add_argument("--start-time", default=DEFAULT_START)
    parser.add_argument("--assume-rain", action="store_true")
    parser.add_argument("--lang", choices=sorted(TEXT), default="ja")
    parser.add_argument("--date", default=None, help="YYYY-MM-DD (default: today in Tokyo)")
    args = parser.parse_args()

    from travel_agent.live_server import CachedWeather

    tools = {"get_weather": CachedWeather()}
    request = {"start_station": args.start, "tags": args.tags.split(","),
               "budget_jpy": args.budget, "people": args.people, "max_spots": args.max_spots,
               "start_time": args.start_time, "lang": args.lang, "date": args.date,
               "assume_rain": True if args.assume_rain else None}
    try:
        final = await build_plan(tools, request)
    except PlanRequestError as exc:
        raise SystemExit(f"error: {exc}") from None
    print(final["itinerary"])


if __name__ == "__main__":
    asyncio.run(_main())
