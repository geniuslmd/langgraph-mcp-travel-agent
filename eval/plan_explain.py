"""Explain a planner choice: the objective's terms for the plan it chose and
for the best plan that contains a named sight, and the gap between the beam
search and an exact solve.

Usage:
    python eval/plan_explain.py --start 調布 --tags temple,nature --max 3 --with 深大寺
    python eval/plan_explain.py gap            # beam against exact on the dev cases -> eval/plan_search_gap.md
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from travel_agent import planner as p  # noqa: E402
from travel_agent.rail_router import get_router  # noqa: E402


def request(start: str, tags: list[str], max_spots: int, time: str = "09:30",
            date: str = "2026-12-16", budget: int = 5000) -> dict:
    req = p.normalize_request({"start_station": start, "tags": tags, "max_spots": max_spots, "people": 1,
                               "budget_jpy": budget, "start_time": time, "date": date, "assume_rain": False})
    return dict(req, rainy=False)


def candidates(req: dict) -> list[dict]:
    return asyncio.run(p._select_candidates(req))["candidates"]


def exact(req: dict, cands: list[dict], must: str | None = None) -> dict | None:
    """The best plan over all sequences of ``cands`` (depth-first, with an
    optimistic bound on what the remaining stops can add). ``must``: only
    plans that contain the spot of this name."""
    router, day = get_router(), dt.date.fromisoformat(req["date"])
    home = router.minutes_from(req["start_station"])
    stops = p._stops(req, cands, day)
    best: dict | None = None
    cap = max((s.worth[1] - p.VISIT_COST for s in stops), default=0.0)

    def total(plan: dict) -> float:
        return plan["score"] - p.RETURN_WEIGHT * p.travel_cost(home.get(plan["station"], 0.0))

    def dfs(plan: dict) -> None:
        nonlocal best
        if plan["selected"] and (must is None or any(s["name_ja"] == must for s in plan["selected"])):
            t = total(plan)
            if best is None or t > best["total"]:
                best = dict(plan, total=t)
        left = req["max_spots"] - len(plan["selected"])
        if left == 0 or (best is not None and plan["score"] + left * cap <= best["total"]):
            return
        for neg_gain, stop, begin in p._options(plan, stops, router):
            dfs(p._extend(plan, neg_gain, stop, begin))

    dfs(p._start_plan(req, p.parse_start_time(req["start_time"])))
    return best


def terms(req: dict, plan: dict) -> list[str]:
    """One line per stop with the objective's terms, then the ride home."""
    router, day = get_router(), dt.date.fromisoformat(req["date"])
    state, out = p._start_plan(req, p.parse_start_time(req["start_time"])), []
    for spot in plan["selected"]:
        mins = p._hop_minutes(state["prev"], state["station"], spot, router.minutes_from(state["station"]))
        arrive = p._depart(state["clock"], state["station"], spot) + mins
        begin = max(arrive, p.spot_hours(spot, day)[0])
        stop, wait = p._stops(req, [spot], day)[0], begin - arrive
        added = p._set_value([*state["worths"], stop.worth]) - p._set_value(state["worths"])
        gain = added - p.hop_cost(mins, wait)
        out.append(f"{spot['name_ja']} ({spot['station']}): popularity {p.popularity(spot):.0f}, "
                   f"worth {stop.worth[1]:.0f} from here, adds {added:.0f}; "
                   f"{mins:.0f} min = -{p.travel_cost(mins):.0f}; wait -{p.WAIT_WEIGHT * wait:.0f}; "
                   f"stop -{p.VISIT_COST:.0f}; gain {gain:+.1f}")
        state = p._extend(state, -gain, stop, begin)
    home = p.travel_cost(router.minutes_from(req["start_station"]).get(state["station"], 0.0))
    total = state["score"] - p.RETURN_WEIGHT * home
    return [*out, f"ride home -{p.RETURN_WEIGHT * home:.0f}", f"total {total:.1f}"]


def beam(req: dict, cands: list[dict]) -> dict:
    day = dt.date.fromisoformat(req["date"])
    return {"selected": p.choose(req, cands, p.parse_start_time(req["start_time"]), day)}


def explain(req: dict, must: str | None) -> str:
    cands = candidates(req)
    lines = [f"## {req['start_station']}, {'+'.join(req['tags'])}, {req['max_spots']} stops", "", "Chosen:", ""]
    lines += [f"- {x}" for x in terms(req, beam(req, cands))]
    if must:
        best = exact(req, cands, must)
        lines += ["", f"Best plan with {must}:" if best else f"No feasible plan with {must}.", ""]
        lines += [f"- {x}" for x in terms(req, best)] if best else []
    return "\n".join(lines)


def gap() -> list[tuple[str, float, float]]:
    """(case, beam score, exact score) for the dev cases of up to 3 stops."""
    from eval import plan_golden as pg

    split = json.loads(pg.SPLIT.read_text(encoding="utf-8"))
    cases = {c["id"]: c for c in pg.load_cases()}
    rows = []
    for cid in pg.dev_ids(split):
        case = cases[cid]
        req = request(case["start"], case["tags"], min(case["max_spots"], 3))
        cands = candidates(req)
        got, best = terms(req, beam(req, cands))[-1], exact(req, cands)
        rows.append((cid, float(got.split()[1]), round(best["total"], 1)))
    return rows


def write_gap(rows: list[tuple[str, float, float]]) -> None:
    short = [r for r in rows if r[2] - r[1] > 0.1]
    lines = ["# Beam search against an exact solve", "",
             "Generated by `python eval/plan_explain.py gap`. Same objective and travel estimates; plans of up to",
             "3 stops over all candidates of each dev case.", "",
             f"The beam (width {p.BEAM_WIDTH}, {p.BRANCH} next stops) finds a worse plan in {len(short)} of "
             f"{len(rows)} cases.", "", "| case | beam | exact |", "|---|---|---|"]
    lines += [f"| {cid} | {a:.1f} | {b:.1f} |" for cid, a, b in short or rows]
    (ROOT / "eval" / "plan_search_gap.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(lines[6])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", nargs="?", choices=("gap",))
    ap.add_argument("--start")
    ap.add_argument("--tags", default="temple")
    ap.add_argument("--max", type=int, default=3)
    ap.add_argument("--with", dest="must", help="also show the best plan that contains this sight (name_ja)")
    args = ap.parse_args()
    if args.cmd == "gap":
        write_gap(gap())
    else:
        print(explain(request(args.start, args.tags.split(","), args.max), args.must))


if __name__ == "__main__":
    main()
