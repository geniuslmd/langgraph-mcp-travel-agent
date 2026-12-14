"""Constraint-based day-itinerary planner (LangGraph StateGraph).

This is the part a plain chat agent demo does not have: planning as a
state machine with verifiable constraints.

    fetch_weather -> select_candidates -> order_route -> budget_check
                          ^                                  |
                          |---- drop most expensive spot ----|
                          (while over budget)

- Weather-aware: if today's precipitation probability (get_weather) is
  >= 50%, candidates are narrowed to indoor spots when any match.
- Route-ordered: spots are sequenced by greedy nearest-neighbour over
  real rail-route minutes from the start station (no LLM guessing).
- Budget-enforced: while the estimated admissions total exceeds the
  budget, the most expensive paid spot is dropped and the plan is
  re-checked. Free spots are never dropped.
- State is checkpointed (LangGraph checkpointer), so a plan can be
  resumed/inspected by thread id.

The planner is deterministic: it calls the same MCP tools as the chat
agent for weather, spots and budget, and the same router code as the
find_rail_route tool (in-process, src/rail_router.py) for travel times and
fares. No LLM decides anything here — every number comes from a tool or
the router.

Usage:
    python src/planner.py --start 新宿 --tags 自然 --budget 3000 --people 2
    python src/planner.py --start 上野 --tags 艺术 --assume-rain
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import sys
from typing import TypedDict

# Same NO_PROXY narrowing as agent.py (see there for the httpx story).
os.environ["NO_PROXY"] = "localhost,127.0.0.1"
os.environ["no_proxy"] = "localhost,127.0.0.1"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402

from rail_router import _load, get_router  # noqa: E402

RAIN_PRECIP_THRESHOLD = 50
# Server-side bounds for request values (the web form's min/max attributes
# are only a hint to the browser).
PEOPLE_RANGE = (1, 9)
MAX_SPOTS_RANGE = (1, 6)
BUDGET_RANGE = (0, 1_000_000)
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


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
    tags = [t for t in (req.get("tags") or []) if isinstance(t, str) and t.strip()]
    if not tags:
        raise PlanRequestError("at least one interest tag is required", "tags")
    req["tags"] = tags
    req["people"] = _clamp(req.get("people", 1), *PEOPLE_RANGE, default=1)
    req["max_spots"] = _clamp(req.get("max_spots", 3), *MAX_SPOTS_RANGE, default=3)
    req["budget_jpy"] = _clamp(req.get("budget_jpy", 3000), *BUDGET_RANGE, default=3000)
    if "start_time" in req:
        minutes = parse_start_time(req["start_time"])
        req["start_time"] = f"{minutes // 60:02d}:{minutes % 60:02d}"
    return req


class PlanState(TypedDict, total=False):
    start_station: str
    tags: list[str]
    budget_jpy: int
    people: int
    max_spots: int
    assume_rain: bool | None
    rainy: bool
    weather_note: str
    candidates: list[dict]
    selected: list[dict]
    legs: list[dict]
    total_cost_jpy: int
    dropped: list[str]
    itinerary: str


def _payload(out) -> dict:
    text = out[0]["text"] if isinstance(out, list) else str(out)
    return json.loads(text[text.index("{") :])


async def build_plan(tools: dict, request: dict) -> dict:
    """Run the planning graph once and return the final state.

    Raises PlanRequestError for a request that cannot be planned.
    """
    request = normalize_request(request)

    async def fetch_weather(state: PlanState) -> PlanState:
        if state.get("assume_rain") is not None:
            rainy = bool(state["assume_rain"])
            return {"rainy": rainy, "weather_note": f"rain assumption forced by caller: rainy={rainy}"}
        # Contract: live_server.get_weather returns
        # {"forecast": [{"date", "temp_max_c", "temp_min_c", "precip_prob_max_pct"}]}
        # or {"error": ...}. The forecast is best-effort: any failure means
        # "assume no rain", never a failed plan.
        try:
            out = await tools["get_weather"].ainvoke({"city": "Tokyo", "days": 1})
            payload = _payload(out)
        except Exception as exc:  # noqa: BLE001 — network/tool failure
            return {"rainy": False, "weather_note": f"weather unavailable ({type(exc).__name__}); assuming no rain"}
        if "error" in payload or not payload.get("forecast"):
            reason = payload.get("error", "empty forecast")
            return {"rainy": False, "weather_note": f"weather unavailable ({reason}); assuming no rain"}
        today = payload["forecast"][0]
        precip = today.get("precip_prob_max_pct")
        if precip is None:
            return {"rainy": False,
                    "weather_note": f"{today.get('date', '?')}: no precipitation forecast; assuming no rain"}
        rainy = precip >= RAIN_PRECIP_THRESHOLD
        return {
            "rainy": rainy,
            "weather_note": (
                f"{today.get('date', '?')}: precip {precip}% -> {'rain mode' if rainy else 'normal mode'}"
            ),
        }

    async def select_candidates(state: PlanState) -> PlanState:
        by_name: dict[str, dict] = {}
        for tag in state["tags"]:
            out = await tools["search_spots"].ainvoke({"tag": tag})
            for spot in _payload(out).get("spots", []):
                by_name[spot["name"] + "@" + spot.get("station", "")] = spot
        candidates = list(by_name.values())
        # Tier-2 (OSM) indoor spots carry no verified opening hours, so the
        # timed layer cannot schedule them honestly — keep them searchable
        # but out of timed plans. Tier-2 outdoor spots are always "open".
        candidates = [s for s in candidates
                      if not (s.get("tier") == 2 and not s.get("hours"))]
        if state["rainy"]:
            indoor = [s for s in candidates if "室内" in s.get("tags", [])]
            if indoor:
                candidates = indoor
        # With the OSM tier-2 catalogue a single tag can match thousands of
        # spots; route-pricing all of them is wasteful. A day trip takes the
        # nearest few dozen — rank by straight-line distance from the start
        # station and cap before any Dijkstra work happens.
        if len(candidates) > 40:
            coords = _load("station_coords.json")
            start = coords.get(state["start_station"])
            if start:
                slon, slat = start[0], start[1]
                def _dist(s: dict) -> float:
                    if "lat" not in s:
                        return 1e18
                    return math.hypot((s["lat"] - slat) * 111.0,
                                      (s["lon"] - slon) * 91.0)
                tier1 = [s for s in candidates if s.get("tier") != 2]
                tier2 = sorted((s for s in candidates if s.get("tier") == 2),
                               key=_dist)[:40]
                candidates = tier1 + tier2
        return {"candidates": candidates}

    def _order_sync(state: PlanState) -> PlanState:
        remaining = list(state["candidates"])
        selected: list[dict] = []
        legs: list[dict] = []
        current = state["start_station"]
        while remaining and len(selected) < state["max_spots"]:
            best, best_min, best_leg = None, float("inf"), None
            for spot in remaining:
                payload = get_router().route(current, spot["station"])
                mins = float(payload.get("total_minutes_approx", 9999))
                # Tier-2 (OSM long-tail) spots compete with a handicap: the
                # curated tier-1 sights win unless the tier-2 spot is much
                # closer. Without this, a broad tag fills the plan with
                # whatever statue happens to stand outside the station.
                # The handicap steers choice only — legs keep real minutes.
                score = mins + (15.0 if spot.get("tier") == 2 else 0.0)
                if score < best_min:
                    best, best_min, best_leg = spot, mins, payload
            if best is None:
                break
            selected.append(best)
            legs.append(
                {
                    "from": current,
                    "to_station": best["station"],
                    "spot": best["name"],
                    "minutes": best_min,
                    "route": best_leg,
                }
            )
            current = best["station"]
            remaining.remove(best)
        return {"selected": selected, "legs": legs}

    async def order_route(state: PlanState) -> PlanState:
        # Dozens of Dijkstra runs: CPU-bound, so keep them off the event
        # loop (the web app serves other requests meanwhile).
        return await asyncio.to_thread(_order_sync, state)

    async def budget_check(state: PlanState) -> PlanState:
        items = [
            {"name": s["name"], "cost_jpy": int(s.get("cost_jpy", 0))} for s in state["selected"]
        ]
        if not items:
            return {"total_cost_jpy": 0}
        out = await tools["estimate_budget"].ainvoke({"items": items, "people": state["people"]})
        payload = _payload(out)
        total = int(payload.get("total_group_jpy", 0))
        result: PlanState = {"total_cost_jpy": total}
        if total > state["budget_jpy"]:
            paid = [s for s in state["selected"] if s.get("cost_jpy", 0) > 0]
            if paid:
                most_expensive = max(paid, key=lambda s: s["cost_jpy"])
                result["candidates"] = [c for c in state["candidates"] if c["name"] != most_expensive["name"]]
                result["dropped"] = state.get("dropped", []) + [most_expensive["name"]]
        return result

    def route_after_budget(state: PlanState) -> str:
        if state["total_cost_jpy"] > state["budget_jpy"] and any(
            s.get("cost_jpy", 0) > 0 for s in state["selected"]
        ) and state.get("dropped"):
            return "order_route"
        return "compose"

    async def compose(state: PlanState) -> PlanState:
        lines = [f"一日行程（出发站: {state['start_station']}，{state['people']} 人）", state["weather_note"]]
        if state.get("dropped"):
            lines.append(f"预算超支，已移除: {', '.join(state['dropped'])}")
        total_travel = 0.0
        for i, (leg, spot) in enumerate(zip(state["legs"], state["selected"]), 1):
            total_travel += leg["minutes"]
            route = leg["route"]
            via = " + ".join(l["line"] for l in route.get("legs", [])) if route else ""
            lines.append(
                f"{i}. {leg['from']} -> {spot['name']}（{leg['to_station']}站，约 {leg['minutes']:.0f} 分钟"
                f"{'，' + via if via else ''}）门票 ¥{spot.get('cost_jpy', 0)}/人，开放 {spot.get('hours', '?')}"
            )
        lines.append(
            f"合计: 移动约 {total_travel:.0f} 分钟，门票合计 ¥{state['total_cost_jpy']}"
            f"（预算 ¥{state['budget_jpy']}，{'达标' if state['total_cost_jpy'] <= state['budget_jpy'] else '仍超支（已无可移除的付费景点）'}）"
        )
        return {"itinerary": "\n".join(lines)}

    graph = StateGraph(PlanState)
    graph.add_node("fetch_weather", fetch_weather)
    graph.add_node("select_candidates", select_candidates)
    graph.add_node("order_route", order_route)
    graph.add_node("budget_check", budget_check)
    graph.add_node("compose", compose)
    graph.add_edge(START, "fetch_weather")
    graph.add_edge("fetch_weather", "select_candidates")
    graph.add_edge("select_candidates", "order_route")
    graph.add_edge("order_route", "budget_check")
    graph.add_conditional_edges("budget_check", route_after_budget, {"order_route": "order_route", "compose": "compose"})
    graph.add_edge("compose", END)

    app = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": request.get("thread_id", "plan-1")}}
    final = await app.ainvoke(request, config=config)
    final["_app"] = app
    final["_config"] = config
    return final


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Constraint-based Tokyo day-itinerary planner")
    parser.add_argument("--start", default="新宿")
    parser.add_argument("--tags", default="自然", help="comma-separated spot tags")
    parser.add_argument("--budget", type=int, default=3000)
    parser.add_argument("--people", type=int, default=1)
    parser.add_argument("--max-spots", type=int, default=3)
    parser.add_argument("--assume-rain", action="store_true")
    args = parser.parse_args()

    from agent import load_tools

    tools = {t.name: t for t in await load_tools()}
    request = {
        "start_station": args.start,
        "tags": args.tags.split(","),
        "budget_jpy": args.budget,
        "people": args.people,
        "max_spots": args.max_spots,
        "assume_rain": True if args.assume_rain else None,
        "thread_id": "cli-plan",
    }
    try:
        final = await build_plan(tools, request)
    except PlanRequestError as exc:
        raise SystemExit(f"error: {exc}")
    print(final["itinerary"])
    snapshot = final["_app"].get_state(final["_config"])
    print(f"\n[checkpointer] state persisted for thread 'cli-plan': {len(snapshot.values.get('selected', []))} spots in final state")


if __name__ == "__main__":
    asyncio.run(_main())


# ---------- schedule layer (phase 2): opening hours as hard constraints ----------

_HOURS = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def _parse_hours(hours: str) -> tuple[int, int] | None:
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


def _fmt(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


async def build_timed_plan(tools: dict, request: dict) -> dict:
    """Run the constraint planner, then lay the chosen spots onto a clock.

    Opening hours become hard constraints: arriving early means waiting for
    opening; a spot whose visit would end after closing time is dropped and
    reported. Travel minutes come from find_rail_route; stay durations from
    the spot data. Fully deterministic — no LLM touches the schedule.
    """
    request = normalize_request(dict({"start_time": "09:30"}, **request))
    final = await build_plan(tools, request)
    router = get_router()
    clock = parse_start_time(request["start_time"])

    timeline, dropped_late, prev_station = [], [], request["start_station"]
    total_travel = 0
    fare_total, fare_complete = 0, True
    for spot in final["selected"]:
        hours = _parse_hours(spot.get("hours", ""))
        if hours is None:
            dropped_late.append({"name": spot["name"], "reason": f"opening hours unknown ({spot.get('hours')!r})"})
            continue
        payload = await asyncio.to_thread(router.route, prev_station, spot["station"])
        if "error" in payload:
            dropped_late.append({"name": spot["name"], "reason": "route lookup failed"})
            continue
        leg_fare = payload.get("fare") or {}
        if leg_fare.get("fare_ic_jpy") is not None:
            fare_total += leg_fare["fare_ic_jpy"]
            fare_complete = fare_complete and bool(leg_fare.get("complete"))
        elif leg_fare:
            fare_complete = False
        travel = int(round(float(payload["total_minutes_approx"])))
        arrive = clock + travel
        open_min, close_min = hours
        start_visit = max(arrive, open_min)
        end_visit = start_visit + int(spot.get("stay_min", 60))
        if end_visit > close_min:
            dropped_late.append({"name": spot["name"],
                                 "reason": f"visit {_fmt(start_visit)}-{_fmt(end_visit)} exceeds closing {_fmt(close_min)}"})
            continue
        timeline.append({
            "name": spot["name"],
            "name_ja": spot.get("name_ja", spot["name"]),
            "name_en": spot.get("name_en", spot["name"]),
            "desc_zh": spot.get("desc_zh", ""), "desc_ja": spot.get("desc_ja", ""),
            "desc_en": spot.get("desc_en", ""),
            "desc_source": spot.get("desc_source", ""), "desc_url": spot.get("desc_url", ""),
            "station": spot["station"],
            "travel_min": travel, "arrive": _fmt(arrive),
            "wait_min": start_visit - arrive,
            "visit": f"{_fmt(start_visit)}-{_fmt(end_visit)}",
            "cost_jpy": spot["cost_jpy"],
        })
        total_travel += travel
        clock = end_visit
        prev_station = spot["station"]

    lines = [f"定时行程（{request.get('start_time', '09:30')} 从 {request['start_station']} 出发）"]
    for i, t in enumerate(timeline, 1):
        wait = f"，等开门 {t['wait_min']} 分钟" if t["wait_min"] > 0 else ""
        lines.append(f"{i}. {t['arrive']} 抵达 {t['name']}（移动 {t['travel_min']} 分钟{wait}），游览 {t['visit']}，门票 ¥{t['cost_jpy']}/人")
    for d in dropped_late:
        lines.append(f"时间排不下，已剔除: {d['name']}（{d['reason']}）")
    spent = sum(t["cost_jpy"] for t in timeline) * int(request.get("people", 1))
    people = int(request.get("people", 1))
    fare_group = fare_total * people
    fare_note = "" if fare_complete else "（一部未定価の区間を含むため目安）"
    lines.append(f"合计: 移动约 {total_travel} 分钟，门票合计 ¥{spent}，交通费约 ¥{fare_group}/组{fare_note}")
    return {"timeline": timeline, "dropped_for_time": dropped_late,
            "total_travel_min": total_travel, "total_cost_jpy": spent,
            "fare_total_jpy": fare_group, "fare_complete": fare_complete,
            "text": "\n".join(lines), "base_plan": final, "request": request}
