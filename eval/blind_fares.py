"""Blind fare set: frozen predictions, truth from official sources, scored once.

The regression set (eval/reference/journeys.json) has been looked at while
the fare model was changed, so its score is a dev number. This set is not:

1. ``sample`` draws station pairs at random (fixed seed) from the network,
   stratified by the operator mix and transfers of the router's route, and
   excludes every pair in the regression set or named together in a test.
   It records the router's IC fare and route for each pair, with the commit
   they were computed at, in eval/blind/pairs.json. It refuses to run again
   unless the file is deleted: the predictions are frozen.
2. Truth is added to eval/blind/truth.json per pair, each with its source
   and date (eval/blind_truth_odpt.py fills what ODPT publishes; the rest
   is looked up by hand on the operators' sites).
3. ``score`` compares the FROZEN predictions with the truth and writes
   eval/blind/score.md. ``score --current`` also routes the pairs with the
   code as it is now; that number is post-hoc (dev), and labelled so.

The truth for a pair is the official IC fare of the route the router chose
at the frozen commit (recorded in pairs.json), so this scores the fare
calculation, not route choice.

Usage:
    python eval/blind_fares.py sample
    python eval/blind_fares.py score [--current]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
from collections import Counter

from travel_agent.paths import ROOT
from travel_agent.rail_router import get_router

BLIND = ROOT / "eval" / "blind"
PAIRS = BLIND / "pairs.json"
TRUTH = BLIND / "truth.json"
SCORE = BLIND / "score.md"
SEED = 20261215
PER_CELL = 10

TOEI_SUBWAY = {"都営浅草線", "都営三田線", "都営新宿線", "都営大江戸線"}


def _group(leg: dict) -> str:
    op = leg["operator"]
    if op == "東日本旅客鉄道":
        return "JR"
    if op == "東京地下鉄":
        return "Metro"
    if op == "東京都" and leg["line"] in TOEI_SUBWAY:
        return "Toei"
    return "private"


def stratum(route: dict) -> str | None:
    """'<operator mix>/<transfers>' for a rail route, None for walk-only."""
    legs = [leg for leg in route.get("legs", []) if leg["operator"] != "徒歩"]
    if not legs:
        return None
    groups = {_group(leg) for leg in legs}
    operators = {leg["operator"] for leg in legs}
    transfers = route.get("transfers", 0)
    if len(operators) == 1:
        mix = groups.pop() if groups != {"private"} else "private"
        return f"{mix}-only/{'0' if transfers == 0 else '1+'}"
    if groups == {"Metro", "Toei"}:
        mix = "Metro+Toei"
    elif "JR" in groups and groups & {"Metro", "Toei"} and "private" not in groups:
        mix = "JR+subway"
    else:
        mix = "mixed-private"
    return f"{mix}/{'1' if transfers <= 1 else '2+'}"


CELLS = [f"{m}/{t}" for m in ("JR-only", "Metro-only", "Toei-only", "private-only") for t in ("0", "1+")] + \
        [f"{m}/{t}" for m in ("Metro+Toei", "JR+subway", "mixed-private") for t in ("1", "2+")]


def excluded_pairs(stations: set[str]) -> set[frozenset]:
    """Pairs in the regression set, and station pairs named on one line of a test."""
    out = set()
    ref = json.loads((ROOT / "eval" / "reference" / "journeys.json").read_text(encoding="utf-8"))
    for j in ref["journeys"]:
        out.add(frozenset((j["from"], j["to"])))
    quoted = re.compile(r"[\"']([^\"'\s]{1,20})[\"']")
    for path in sorted((ROOT / "tests").glob("*.py")):
        for line in path.read_text(encoding="utf-8").splitlines():
            names = [n for n in quoted.findall(line) if n in stations]
            out.update(frozenset((a, b)) for a in names for b in names if a != b)
    return out


def _prediction(route: dict) -> dict:
    fare = route.get("fare") or {}
    return {
        "fare_ic_jpy": fare.get("fare_ic_jpy"),
        "complete": fare.get("complete"),
        "transfers": route.get("transfers"),
        "legs": [{"line": leg["line"], "operator": leg["operator"], "from": leg["from"], "to": leg["to"]}
                 for leg in route.get("legs", [])],
    }


def _commit() -> str:
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "src", "data"], cwd=ROOT,
                           capture_output=True, text=True).stdout.strip()
    if dirty:
        raise SystemExit("src/ or data/ has uncommitted changes: predictions must come from a commit")
    return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()


def sample() -> int:
    if PAIRS.exists():
        raise SystemExit(f"{PAIRS.relative_to(ROOT)} exists: the predictions are frozen")
    commit = _commit()
    router = get_router()
    stations = sorted(router.stations()) if callable(router.stations) else sorted(router.stations)
    skip = excluded_pairs(set(stations))
    rng = random.Random(SEED)
    cells: dict[str, list] = {c: [] for c in CELLS}
    seen: set[frozenset] = set()
    draws = 0
    while any(len(v) < PER_CELL for v in cells.values()) and draws < 200_000:
        draws += 1
        a, b = rng.sample(stations, 2)
        key = frozenset((a, b))
        if key in seen or key in skip:
            continue
        seen.add(key)
        route = router.route(a, b)
        cell = stratum(route) if "error" not in route else None
        if cell in cells and len(cells[cell]) < PER_CELL:
            cells[cell].append({"id": f"B{sum(map(len, cells.values())) + 1:03d}", "from": a, "to": b,
                                "stratum": cell, "predicted": _prediction(route)})
    pairs = [p for c in CELLS for p in cells[c]]
    BLIND.mkdir(exist_ok=True)
    PAIRS.write_text(json.dumps({
        "_meta": {
            "what": "Blind fare set: station pairs drawn at random, with the router's prediction frozen.",
            "commit": commit, "seed": SEED, "per_cell": PER_CELL, "draws": draws,
            "excluded": "pairs in eval/reference/journeys.json and pairs named together in tests/",
            "cells": {c: len(cells[c]) for c in CELLS},
        },
        "pairs": pairs,
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(pairs)} pairs from {draws} draws at {commit}: {dict(Counter(p['stratum'] for p in pairs))}")
    return 0


def _rows(pairs: list[dict], truth: dict, current: bool) -> list[dict]:
    router = get_router() if current else None
    rows = []
    for p in pairs:
        t = truth.get(p["id"]) or {}
        row = {**p, "truth": t.get("fare_ic_jpy"), "source": t.get("source")}
        row["frozen_exact"] = row["truth"] is not None and p["predicted"]["fare_ic_jpy"] == row["truth"]
        if router is not None:
            now = (router.route(p["from"], p["to"]).get("fare") or {}).get("fare_ic_jpy")
            row["current"] = now
            row["current_exact"] = row["truth"] is not None and now == row["truth"]
        rows.append(row)
    return rows


def score(current: bool) -> int:
    data = json.loads(PAIRS.read_text(encoding="utf-8"))
    truth = json.loads(TRUTH.read_text(encoding="utf-8")) if TRUTH.exists() else {"pairs": {}}
    rows = _rows(data["pairs"], truth["pairs"], current)
    known = [r for r in rows if r["truth"] is not None]
    hits = sum(r["frozen_exact"] for r in known)
    commit = data["_meta"]["commit"]
    lines = [
        "# Blind fare set — score",
        "",
        f"Generated by `python eval/blind_fares.py score{' --current' if current else ''}`. Do not edit by hand.",
        "",
        f"- Pairs: {len(rows)} (seed {data['_meta']['seed']}, {data['_meta']['per_cell']} per stratum); "
        f"truth recorded for {len(known)}, still to look up for {len(rows) - len(known)}.",
        f"- **Blind score (predictions frozen at commit {commit}): {hits}/{len(known)} IC fares exact.**",
    ]
    if current:
        now = sum(r["current_exact"] for r in known)
        lines.append(f"- Post-hoc (dev) score with the current code: {now}/{len(known)}. "
                     "Not blind: fare rules were changed after the blind score was seen.")
    lines += ["", "| Stratum | Truth known | Exact (frozen) |", "|---|---:|---:|"]
    for cell in CELLS:
        rs = [r for r in known if r["stratum"] == cell]
        n_all = sum(r["stratum"] == cell for r in rows)
        lines.append(f"| {cell} | {len(rs)}/{n_all} | {sum(r['frozen_exact'] for r in rs)} |")
    lines += ["", "| ID | From | To | Stratum | Truth | Frozen | " + ("Current | " if current else "") + "Source |",
              "|---|---|---|---|---:|---:|" + ("---:|" if current else "") + "---|"]
    for r in known:
        mark = "" if r["frozen_exact"] else " ✗"
        cur = f" {r['current']}{'' if r['current_exact'] else ' ✗'} |" if current else ""
        lines.append(f"| {r['id']} | {r['from']} | {r['to']} | {r['stratum']} | {r['truth']} | "
                     f"{r['predicted']['fare_ic_jpy']}{mark} |{cur} {r['source']} |")
    SCORE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"blind (frozen at {commit}): {hits}/{len(known)}"
          + (f"; post-hoc current: {sum(r['current_exact'] for r in known)}/{len(known)}" if current else ""))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=("sample", "score"))
    ap.add_argument("--current", action="store_true", help="also score the current code (post-hoc, dev)")
    args = ap.parse_args()
    return sample() if args.command == "sample" else score(args.current)


if __name__ == "__main__":
    raise SystemExit(main())
