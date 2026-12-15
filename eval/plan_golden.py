"""Plan-quality golden set: score the planner against expectations written
before looking at its output (eval/plan_golden.json).

The cases are split once, with a fixed seed, into a dev set (used to tune
the ranking) and a held-out set (scored once, at the end, to report how
well the tuned ranking generalises). The split is committed before any
tuning; ``score heldout`` refuses to run a second time so the held-out
number cannot be tuned against. It was run on 2026-12-15 at a74671c; cases
added since are dev cases (``dev_added``).

Usage:
    python eval/plan_golden.py split            # write eval/plan_golden_split.json
    python eval/plan_golden.py tune             # grid search on dev -> eval/plan_golden_tuning.md
    python eval/plan_golden.py score dev        # -> eval/plan_golden_dev.md
    python eval/plan_golden.py score heldout    # -> eval/plan_golden_heldout.md (once)
"""
from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import random
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "eval" / "plan_golden.json"
SPLIT = ROOT / "eval" / "plan_golden_split.json"
SEED = 20261215
HELDOUT_N = 10
REQUEST = {"start_time": "09:30", "date": "2026-12-16", "assume_rain": False,
           "people": 1, "budget_jpy": 5000}
CHECKS = ("any_of", "must_not_include", "min_stops", "max_hop_min", "max_unknown", "max_travel_share")


def load_cases() -> list[dict]:
    return json.loads(CASES.read_text(encoding="utf-8"))["cases"]


def make_split(cases: list[dict]) -> dict:
    ids = sorted(c["id"] for c in cases)
    heldout = sorted(random.Random(SEED).sample(ids, HELDOUT_N))
    return {"seed": SEED, "dev": [i for i in ids if i not in heldout], "heldout": heldout}


def _matches(entry: str, spot: dict) -> bool:
    name, _, station = entry.partition("@")
    return spot.get("name_ja") == name and (not station or spot.get("station") == station)


def _known(spot: dict) -> bool:
    return spot.get("tier", 1) == 1 or spot.get("desc_source") == "Wikipedia"


def check(case: dict, selected: list[dict], legs: list[dict]) -> dict[str, bool]:
    """Which of the case's expectations the plan meets (only those it sets)."""
    out: dict[str, bool] = {}
    if case.get("any_of"):
        out["any_of"] = all(any(_matches(e, s) for e in group for s in selected) for group in case["any_of"])
    if case.get("must_not_include"):
        out["must_not_include"] = not any(_matches(e, s) for e in case["must_not_include"] for s in selected)
    if "min_stops" in case:
        out["min_stops"] = len(selected) >= case["min_stops"]
    if "max_hop_min" in case:
        out["max_hop_min"] = all(leg["minutes"] <= case["max_hop_min"] for leg in legs)
    if "max_unknown" in case:
        out["max_unknown"] = sum(not _known(s) for s in selected) <= case["max_unknown"]
    if "max_travel_share" in case:
        travel = sum(leg["minutes"] for leg in legs)
        stay = sum(leg["end"] - leg["start"] for leg in legs)
        out["max_travel_share"] = bool(legs) and travel / (travel + stay) <= case["max_travel_share"]
    return out


def run_case(case: dict) -> tuple[dict, list[dict], list[dict]]:
    from travel_agent.planner import build_plan

    req = dict(REQUEST, start_station=case["start"], tags=case["tags"], max_spots=case["max_spots"])
    state = asyncio.run(build_plan({}, req))
    return check(case, state["selected"], state["legs"]), state["selected"], state["legs"]


# The grid searched on the dev cases (planner weights, see planner.py).
GRID = {
    "CURATED_VALUE": [30.0, 40.0],
    "FAME_VALUE": [30.0, 45.0],
    "WIKI_VALUE": [15.0, 30.0, 45.0],
    # 201: the same bonus for any article longer than a stub; 10,000: by length.
    "WIKI_FULL_CHARS": [201, 10_000],
    "PARK_AREA_VALUE": [15.0, 22.5],
    "REPEAT_DISCOUNT": [0.75, 0.85],
}


HELDOUT_NOTE = """Held-out: scored once, at a74671c (`eval/plan_golden_heldout.md`), and with the older greedy
ranking (5445961) for a baseline; never with a later ranking. One exposure to know about: on 2026-12-15 the
plans of 22 other requests were read by eye with the ranking of that day (between a74671c and the current
one), and two of them touch the held-out set: 押上 + viewpoint, the same start and tag as `oshiage-viewpoint`,
and 両国 + museum, history, close to `ryogoku-museum`. Nothing was changed because of those two plans. Another
of the 22, 浦和 + shrine, did lead to the round6-local cases."""


def dev_ids(split: dict) -> list[str]:
    """The dev cases: the original half and those added after the split."""
    return [*split["dev"], *split.get("dev_added", [])]


def _apply(params: dict) -> None:
    from travel_agent import planner

    for key, val in params.items():
        setattr(planner, key, val)


def tune() -> list[tuple]:
    """Score every grid point on the dev cases only; best first."""
    split = json.loads(SPLIT.read_text(encoding="utf-8"))
    cases = {c["id"]: c for c in load_cases()}
    from travel_agent import planner

    saved = {k: getattr(planner, k) for k in GRID}
    grid = [dict(zip(GRID, combo)) for combo in itertools.product(*GRID.values())]
    results: list[list[dict]] = [[] for _ in grid]
    try:
        for cid in dev_ids(split):  # case by case: the router's caches stay warm
            for params, got in zip(grid, results):
                _apply(params)
                got.append(run_case(cases[cid])[0])
    finally:
        for k, v in saved.items():
            setattr(planner, k, v)
    rows = [(sum(all(r.values()) for r in got), sum(sum(r.values()) for r in got), params)
            for params, got in zip(grid, results)]
    rows.sort(key=lambda r: (-r[0], -r[1]))
    return rows


def write_tuning(rows: list[tuple], path: Path) -> None:
    lines = ["# Plan ranking: grid search on the dev set", "",
             f"Generated by `python eval/plan_golden.py tune` at commit {_commit()}. Only the dev cases",
             "of `eval/plan_golden_split.json` are scored; the held-out cases are not run.", "",
             "Score: cases passed, then individual checks passed. The planner uses the best row.", "",
             "| cases | checks | " + " | ".join(GRID) + " |", "|---" * (len(GRID) + 2) + "|"]
    for ok, checks, p in rows[:12]:
        lines.append(f"| {ok} | {checks} | " + " | ".join(str(p[k]) for k in GRID) + " |")
    lines += ["", f"({len(rows)} grid points; top 12 shown.)", "",
              "Is the article bonus better by length or the same for every article? Best row of each:", "",
              "| bonus | cases | checks |", "|---|---|---|"]
    for name, full in (("by length", 10_000), ("same for every article", 201)):
        ok, checks, _ = next(r for r in rows if r[2]["WIKI_FULL_CHARS"] == full)
        lines.append(f"| {name} | {ok} | {checks} |")
    lines += ["", HELDOUT_NOTE, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def _commit() -> str:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "src", "data"], cwd=ROOT,
                           capture_output=True, text=True).stdout.strip()
    return head + (" (uncommitted changes in src/ or data/)" if dirty else "")


def score(which: str) -> dict:
    split = json.loads(SPLIT.read_text(encoding="utf-8"))
    cases = {c["id"]: c for c in load_cases()}
    rows, passed, per_check = [], 0, {k: [0, 0] for k in CHECKS}
    groups = defaultdict(list)
    for cid in (split["heldout"] if which == "heldout" else dev_ids(split)):
        result, selected, legs = run_case(cases[cid])
        ok = all(result.values())
        passed += ok
        for k, v in result.items():
            per_check[k][0] += v
            per_check[k][1] += 1
        stops = " → ".join(f"{s['name_ja']} ({leg['minutes']}分)" for s, leg in zip(selected, legs)) or "(none)"
        failed = ", ".join(k for k, v in result.items() if not v)
        groups[cases[cid].get("added", "original")] += [ok]
        rows.append(f"| {cid} | {'pass' if ok else 'FAIL: ' + failed} | {stops} |")
    return {"which": which, "passed": passed, "total": len(rows), "rows": rows,
            "groups": {g: (sum(v), len(v)) for g, v in groups.items()},
            "per_check": {k: v for k, v in per_check.items() if v[1]}}


def write_report(res: dict, path: Path) -> None:
    lines = [f"# Plan golden set: {res['which']}", "",
             f"Generated by `python eval/plan_golden.py score {res['which']}` at commit {_commit()}.",
             "Cases and expectations: `eval/plan_golden.json`; split: `eval/plan_golden_split.json`.", "",
             f"**{res['passed']}/{res['total']} cases pass** (a case passes when every expectation it sets holds).",
             "", "By origin: " + ", ".join(f"{g} {a}/{b}" for g, (a, b) in res["groups"].items()) + ".",
             "", "| check | passed |", "|---|---|"]
    lines += [f"| {k} | {a}/{b} |" for k, (a, b) in res["per_check"].items()]
    lines += ["", "| case | result | plan (hop minutes) |", "|---|---|---|", *res["rows"], ""]
    if res["which"] == "dev":
        lines += [HELDOUT_NOTE, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("split")
    sub.add_parser("tune")
    sc = sub.add_parser("score")
    sc.add_argument("which", choices=("dev", "heldout"))
    args = ap.parse_args()
    if args.cmd == "split":
        if SPLIT.exists():
            print(f"{SPLIT.name} exists; the split is fixed", file=sys.stderr)
            return 1
        SPLIT.write_text(json.dumps(make_split(load_cases()), indent=1) + "\n", encoding="utf-8")
        return 0
    if args.cmd == "score" and args.which == "heldout" and (ROOT / "eval" / "plan_golden_heldout.md").exists():
        print("the held-out set was scored once, at a74671c; it is not fresh any more", file=sys.stderr)
        return 1
    if args.cmd == "tune":
        rows = tune()
        write_tuning(rows, ROOT / "eval" / "plan_golden_tuning.md")
        print("best:", rows[0])
        return 0
    out = ROOT / "eval" / f"plan_golden_{args.which}.md"
    if args.which == "heldout" and out.exists():
        print(f"{out.name} exists: the held-out set is scored once", file=sys.stderr)
        return 1
    res = score(args.which)
    write_report(res, out)
    print(f"{args.which}: {res['passed']}/{res['total']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
