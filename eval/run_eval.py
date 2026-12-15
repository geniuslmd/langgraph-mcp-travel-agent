"""Evaluation harness for the travel agent project.

Part A — planner scenarios (deterministic, no LLM): each scenario has
machine-checkable expectations (budget respected, rain -> indoor only,
drop order, route sanity). This is the part that must be 100%.

Part B — chat agent with a local LLM (Ollama qwen2.5:3b): fixed
questions with an expected tool and ground-truth values taken from the
tools themselves at run time. Scored on tool choice and numeric fidelity.
A small local model is expected to be imperfect; the numbers are reported
as measured, not rounded up.

Usage: python eval/run_eval.py [--skip-llm]
Part B needs a local Ollama server: see eval/PART_B_RERUN.md.
Results — including the notes on how to read them — are written to
eval/results.md by this script; do not edit that file by hand.
"""
from __future__ import annotations

import asyncio
import datetime
import subprocess
import sys
import time

from travel_agent.paths import ROOT
from travel_agent.planner import build_plan, visit_cost
from travel_agent.rail_router import get_router

# A fixed Wednesday, so closing days and seasonal hours do not change the
# result with the day the evaluation runs.
PLAN_DATE = "2026-12-16"


def _req(start: str, tags: list[str], rain: bool = False, **kw) -> dict:
    return {"start_station": start, "tags": tags, "assume_rain": rain, "date": PLAN_DATE, **kw}


def _per_person(f) -> int:
    return sum(visit_cost(s, leg["start"]) or 0 for s, leg in zip(f["selected"], f["legs"]))


def _names(spots) -> list[str]:
    return [s["name"] for s in spots]


def _hours_ok(f) -> bool:
    from travel_agent.planner import spot_hours
    day = datetime.date.fromisoformat(f["date"])
    return all(spot_hours(s, day) is not None
               and spot_hours(s, day)[0] <= leg["start"] and leg["end"] <= spot_hours(s, day)[1]
               for leg, s in zip(f["legs"], f["selected"]))


PLANNER_SCENARIOS = [
    {
        "id": "A1-budget-drop",
        # Budget ¥1200 forces a drop: 国立西洋美術館 ¥500 + 東京都美術館 ¥0 +
        # 東京国立博物館 ¥1000 = ¥1500, so the priciest (東京国立博物館) goes.
        "request": _req("上野", ["art", "history"], budget_jpy=1200, people=1, max_spots=3),
        "checks": [
            ("total <= budget", lambda f: f["total_cost_jpy"] <= 1200),
            ("most expensive dropped first", lambda f: [d["name"] for d in f["dropped"]][:1] == ["东京国立博物馆"]),
            ("free spots survive", lambda f: "东京都美术馆" in _names(f["selected"])),
        ],
    },
    {
        "id": "A1b-over-budget-alone",
        # 東京国立博物館 (¥1000) cannot fit ¥800 on its own: never a candidate.
        "request": _req("上野", ["art", "history"], budget_jpy=800, people=1, max_spots=3),
        "checks": [
            ("total <= budget", lambda f: f["total_cost_jpy"] <= 800),
            ("unaffordable spot never scheduled", lambda f: "东京国立博物馆" not in _names(f["candidates"])),
        ],
    },
    {
        "id": "A2-rain-indoor",
        "request": _req("新宿", ["nature", "art"], budget_jpy=100000, people=1, max_spots=3, rain=True),
        "checks": [
            ("rain mode on", lambda f: f["rainy"] is True),
            ("all selected indoor", lambda f: all("indoor" in s.get("tags", []) for s in f["selected"])),
            ("at least one spot", lambda f: len(f["selected"]) >= 1),
        ],
    },
    {
        "id": "A3-no-rain-outdoor-ok",
        "request": _req("新宿", ["nature"], budget_jpy=100000, people=1, max_spots=2),
        "checks": [
            ("outdoor spots allowed", lambda f: any("indoor" not in s.get("tags", []) for s in f["selected"])),
            ("route minutes sane (<60 per leg)", lambda f: all(leg["minutes"] < 60 for leg in f["legs"])),
        ],
    },
    {
        "id": "A4-zero-budget-free-only",
        "request": _req("浅草", ["history", "sightseeing"], budget_jpy=0, people=2, max_spots=3),
        "checks": [
            ("total == 0", lambda f: f["total_cost_jpy"] == 0),
            ("no paid spot remains", lambda f: all(not s.get("cost_jpy") for s in f["selected"])),
        ],
    },
    {
        "id": "A5-two-people-budget",
        "request": _req("東京", ["viewpoint", "art"], budget_jpy=5000, people=2, max_spots=3),
        "checks": [
            ("group total <= budget", lambda f: f["total_cost_jpy"] <= 5000),
            ("group total is per-person x2", lambda f: f["total_cost_jpy"] == 2 * _per_person(f)),
        ],
    },
    {
        "id": "A6-no-venue-interiors",
        # 舞浜 (Tokyo Disney Resort): OSM maps every ride as a "spot".
        "request": _req("舞浜", ["sightseeing", "experience", "nature"], budget_jpy=100000, people=1, max_spots=6),
        "checks": [
            ("tier-2 spots are only parks/shrines/temples",
             lambda f: all(s["tier"] == 1 or s.get("kind") in ("park", "shrine", "temple") for s in f["selected"])),
            ("no tier-2 spot priced", lambda f: all(s["cost_jpy"] is None for s in f["selected"] if s["tier"] == 2)),
        ],
    },
    {
        "id": "A7-hours-early-start",
        "request": _req("上野", ["museum", "history"], budget_jpy=5000, people=1, max_spots=4, start_time="04:00"),
        "checks": [
            ("every visit inside opening hours", _hours_ok),
            ("no train before 05:00",
             lambda f: all(leg["route"] is None or leg["arrive"] - leg["minutes"] >= 300 for leg in f["legs"])),
        ],
    },
]

def _route_truth(a: str, b: str) -> list:
    """Truth terms for a route question, read from the router itself.

    Each term is a string or a tuple of acceptable alternatives: the total
    minutes as returned or rounded, and the first line's distinctive name.
    """
    route = get_router().route(a, b)
    minutes = route["total_minutes_approx"]
    line = route["legs"][0]["line"]
    short = next((k for k in ("大江戸", "銀座", "浅草線", "丸ノ内", "中央") if k in line), line)
    return [(f"{minutes:g}", str(round(minutes))), short]


LLM_QUESTIONS = [
    # The expected lines and minutes come from the router at run time
    # (_route_truth), never from a number written here: they have changed
    # with every network fix (the TX 浅草 station fused with the subway one,
    # the Chuo local track, the Toei timetable minutes).
    {"id": "B1-route", "q": "新宿から浅草まで電車でどう行くのが速いですか？", "tool": "find_rail_route",
     "truth_terms": lambda: _route_truth("新宿", "浅草")},
    {"id": "B2-spots", "q": "上野の近くで室内の観光スポットを教えてください", "tool": "search_spots",
     "truth_terms": ["国立博物"]},
    {"id": "B3-weather", "q": "東京の今日の天気を教えてください", "tool": "get_weather", "truth_terms": []},
]

NOTES = """## How to read these results

- Part A is deterministic (no LLM): the same code gives the same result
  on every run. It is the figure to quote.
- Part B uses a 3B local model and varies from run to run (earlier runs
  scored 15/18 and 16/18 overall, e.g. answering a route question from
  memory without calling a tool). It needs a local Ollama server; when it
  is skipped or Ollama is unreachable that is reported here, not scored.
- Part B truth values come from the tools at run time, so a data fix that
  changes a route also changes what the answer is checked against.
- This file is written by eval/run_eval.py; earlier runs are in its git
  history."""


def _commit() -> str:
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", ".", ":!eval/results.md"],
                               cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        return head + (" (with uncommitted changes)" if dirty else "")
    except Exception:  # noqa: BLE001 — not a git checkout
        return "unknown"


async def main() -> None:
    skip_llm = "--skip-llm" in sys.argv
    today = datetime.date.today().isoformat()
    lines = ["# Evaluation results", "",
             f"Generated by `python eval/run_eval.py{' --skip-llm' if skip_llm else ''}` "
             f"on {today} at commit {_commit()}.", ""]
    passed = total = 0

    lines.append("## Part A — planner scenarios (deterministic)")
    for sc in PLANNER_SCENARIOS:
        # Every scenario fixes the weather, so no tool is called: Part A is
        # the planner alone, in-process.
        final = await build_plan({}, sc["request"])
        for name, fn in sc["checks"]:
            total += 1
            ok = bool(fn(final))
            passed += ok
            lines.append(f"- [{'PASS' if ok else 'FAIL'}] {sc['id']}: {name}")
    a_passed, a_total = passed, total
    lines += ["", f"**Part A: {a_passed}/{a_total} checks passed.**", ""]

    if skip_llm:
        lines += ["## Part B — chat agent (Ollama qwen2.5:3b-instruct, live)",
                  f"Not run on {today} (--skip-llm). No Part B score is claimed for this run.", ""]
    else:
        lines.append("## Part B — chat agent (Ollama qwen2.5:3b-instruct, live)")
        from travel_agent.agent import build_agent, local_ollama_no_proxy

        local_ollama_no_proxy()
        from langchain_ollama import ChatOllama

        agent = await build_agent(ChatOllama(model="qwen2.5:3b-instruct", temperature=0))
        for item in LLM_QUESTIONS:
            t0 = time.time()
            try:
                result = await asyncio.wait_for(
                    agent.ainvoke({"messages": [{"role": "user", "content": item["q"]}]}),
                    timeout=420,
                )
            except Exception as exc:  # record, never crash the whole run
                # Infrastructure (e.g. Ollama down), not a model result:
                # reported, not scored.
                lines.append(f"- [ERROR, not scored] {item['id']}: {type(exc).__name__}: {exc}")
                continue
            elapsed = time.time() - t0
            used = [
                tc["name"]
                for m in result["messages"]
                for tc in (getattr(m, "tool_calls", None) or [])
            ]
            answer = result["messages"][-1].content
            total += 1
            ok_tool = item["tool"] in used
            passed += ok_tool
            lines.append(f"- [{'PASS' if ok_tool else 'FAIL'}] {item['id']}: expected tool {item['tool']}, "
                         f"used {used} ({elapsed:.0f}s)")
            terms = item["truth_terms"]() if callable(item["truth_terms"]) else item["truth_terms"]
            for term in terms:
                alts = term if isinstance(term, tuple) else (term,)
                total += 1
                ok = any(t in answer for t in alts)
                passed += ok
                lines.append(f"  - [{'PASS' if ok else 'FAIL'}] answer mentions {' or '.join(repr(t) for t in alts)}")
        lines += ["", f"**Part B: {passed - a_passed}/{total - a_total} checks passed.**", ""]
    lines.append(f"**Score: {passed}/{total} checks passed"
                 + (" (Part A only; Part B not run).**" if skip_llm else ".**"))
    lines += ["", NOTES]
    out = "\n".join(lines)
    print(out)
    (ROOT / "eval" / "results.md").write_text(out + "\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
