"""Compare a few ranking variants, each declared before it was run, on the dev
cases (eval/plan_golden.json). The held-out sets are not touched.

Problem: the number of Wikipedia language editions decided too much. From
西新井 the plan went to 浅草寺 and never to 西新井大師; 亀戸, 本八幡 and
御茶ノ水 + shrine got the same three shrines in central Tokyo.

Variants (VARIANTS below), simplest first:
  none        the ranking of a653c7c
  views       fame from reads of the Japanese article over 12 months
              (wiki_views) instead of language editions; 1,000 reads a year
              or fewer -> 0, 100,000 -> 1, log scale
  local       language editions, and every value divided by
              1 + minutes from the start station / LOCAL_MIN
  views+local both

Each gets the same small grid: FAME_VALUE, and LOCAL_MIN where it applies.
The other weights stay as they are.

Choice, fixed beforehand: most dev cases passed, then most sights found. A
variant with more parts must pass at least two more cases than the best
simpler one. A setting that breaks a regression test (tests/test_planner.py)
or one of the reviewer's round 6 cases is out.

Second step, declared after the first run and before its own. The first run
(commit 2bf4996's planner) had views+local far ahead, 55 of 64 against 46, but
every setting with locality is out by the rule above: from 大宮 the plan stops
after 大宮公園, because its neighbours, as far from the start, are discounted
by that distance and then pay for the way home as well. Two ways not to count
it twice, both with page views and the same grid:
  views+local, no way home    the way-home term is dropped (RETURN_WEIGHT 0)
  views+local fame            only the fame part of the value is discounted
Same choice rule, applied to all six. `out` in the table names the regression
tests a setting breaks: 大宮 (大宮 + park must plan three parks) and flagships
(新宿御苑 and 明治神宮 worth over 1.2 times 千鳥ヶ淵, 目黒川沿岸 and ミヤシタパーク).

Usage: python eval/plan_variants.py    # -> eval/plan_variants.md
"""
from __future__ import annotations

import itertools
import json
import math
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from eval import plan_golden as pg  # noqa: E402

FAMES = [30.0, 45.0, 60.0]
LOCALS = [30.0, 60.0]
NOT_LOCAL = [math.inf]  # value / (1 + t / inf): unchanged
VARIANTS = {
    "none": {"FAME_BY": ["langs"], "FAME_VALUE": FAMES, "LOCAL_MIN": NOT_LOCAL},
    "views": {"FAME_BY": ["views"], "FAME_VALUE": FAMES, "LOCAL_MIN": NOT_LOCAL},
    "local": {"FAME_BY": ["langs"], "FAME_VALUE": FAMES, "LOCAL_MIN": LOCALS},
    "views+local": {"FAME_BY": ["views"], "FAME_VALUE": FAMES, "LOCAL_MIN": LOCALS},
    "views+local, no way home": {"FAME_BY": ["views"], "FAME_VALUE": FAMES, "LOCAL_MIN": LOCALS,
                                 "RETURN_WEIGHT": [0.0]},
    "views+local fame": {"FAME_BY": ["views"], "FAME_VALUE": FAMES, "LOCAL_MIN": LOCALS, "LOCAL_ON": ["fame"]},
}


def fame_by_langs(spot: dict) -> float:
    """The fame of a653c7c: language editions, log scale, 40 -> 1."""
    return min(math.log1p(spot.get("wiki_langs") or 0) / math.log1p(40), 1.0)


def fame_by_views(spot: dict) -> float:
    """Reads of the Japanese article in a year, log scale, 1,000 -> 0, 100,000 -> 1."""
    return math.log(min(max(spot.get("wiki_views") or 0, 1_000), 100_000) / 1_000) / math.log(100)


def worth_local_fame(spot: dict, tags: list[str], from_start: float = 0.0) -> tuple[str, float]:
    from travel_agent import planner as p

    pos, tag = p.matched_tag(spot, tags)
    far = p.FAME_VALUE * p.fame(spot) * (1 - 1 / (1 + from_start / p.LOCAL_MIN))
    return tag, (p.popularity(spot) - far) * max(1.0 - p.TAG_POSITION_DISCOUNT * pos, 0.0)


def _use(params: dict, saved: dict) -> None:
    pg._apply({"fame": fame_by_langs if params["FAME_BY"] == "langs" else fame_by_views,
               "FAME_VALUE": params["FAME_VALUE"], "LOCAL_MIN": params["LOCAL_MIN"],
               "RETURN_WEIGHT": params.get("RETURN_WEIGHT", 1.0),
               "worth": worth_local_fame if params.get("LOCAL_ON") else saved["worth"]})


def broken() -> list[str]:
    """The regression tests of tests/test_planner.py this setting breaks."""
    from travel_agent import planner as p

    spots = {s["name_ja"]: p.popularity(s) for s in p.catalogue.all_spots() if s.get("tier", 1) == 1}
    parks = pg.run_case({"start": "大宮", "tags": ["park"], "max_spots": 5, "budget_jpy": 0})[1]
    ok = {"大宮": len(parks) >= 3,
          "flagships": min(spots["新宿御苑"], spots["明治神宮"])
          > 1.2 * max(spots["千鳥ヶ淵"], spots["目黒川沿岸"], spots["ミヤシタパーク"])}
    return [k for k, v in ok.items() if not v]


def run() -> list[dict]:
    from travel_agent import planner

    by_id = {c["id"]: c for c in pg.load_cases()}
    cases = [by_id[i] for i in pg.dev_ids(json.loads(pg.SPLIT.read_text(encoding="utf-8")))]
    rows = []
    saved = {k: getattr(planner, k) for k in ("fame", "worth", "FAME_VALUE", "LOCAL_MIN", "RETURN_WEIGHT")}
    try:
        for name, grid in VARIANTS.items():
            for combo in itertools.product(*grid.values()):
                params = dict(zip(grid, combo))
                _use(params, saved)
                groups, failed, sights = Counter(), [], 0
                for c in cases:
                    res = pg.run_case(c)[0]
                    sights += res.get("any_of", True)
                    if all(res.values()):
                        groups[c.get("added", "original")] += 1
                    else:
                        failed.append(c["id"])
                rows.append({"variant": name, **params, "passed": sum(groups.values()), "sights": sights,
                             "groups": groups, "failed": failed, "broken": broken(), "total": len(cases)})
                print(name, params, rows[-1]["passed"], sights, flush=True)
    finally:
        pg._apply(saved)
    return rows


def _min(row: dict) -> str:
    return f"{row['LOCAL_MIN']:g}" if math.isfinite(row["LOCAL_MIN"]) else "-"


def write(rows: list[dict], path: Path) -> None:
    names = ["original", "round6-review", "round6-own", "round6-local", "round7-review", "round7-own"]
    lines = ["# Ranking variants on the dev cases", "",
             f"Generated by `python eval/plan_variants.py` at commit {pg._commit()}. The variants, the grid and the",
             "rule for choosing were committed before the first run; see the docstring. Dev cases only.",
             "",
             "| variant | FAME_VALUE | LOCAL_MIN | cases | sights | out | " + " | ".join(names) + " |",
             "|---" * (6 + len(names)) + "|"]
    for r in rows:
        lines.append(f"| {r['variant']} | {r['FAME_VALUE']:g} | {_min(r)} | {r['passed']}/{r['total']} | "
                     f"{r['sights']} | {', '.join(r['broken'])} | " + " | ".join(str(r["groups"][n]) for n in names) + " |")
    lines += ["", "Cases failed by the best setting of each variant (of those not out, if any):", ""]
    for name in VARIANTS:
        own = [r for r in rows if r["variant"] == name]
        best = max([r for r in own if not r["broken"]] or own, key=lambda r: (r["passed"], r["sights"]))
        lines.append(f"- **{name}** (FAME_VALUE {best['FAME_VALUE']:g}, LOCAL_MIN {_min(best)}): "
                     + ", ".join(best["failed"]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    result = run()
    write(result, ROOT / "eval" / "plan_variants.md")
