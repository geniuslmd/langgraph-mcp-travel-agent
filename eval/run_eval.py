"""Evaluation harness for the travel agent project.

Part A — planner scenarios (deterministic, no LLM): each scenario has
machine-checkable expectations (budget respected, rain -> indoor only,
drop order, route sanity). This is the part that must be 100%.

Part B — chat agent with a local LLM (Ollama qwen2.5:3b): fixed
questions with an expected tool and ground-truth values taken from the
tools themselves. Scored on tool choice and numeric fidelity. A small
local model is expected to be imperfect; the numbers are reported
as measured, not rounded up.

Usage: python eval/run_eval.py [--skip-llm]
Results are written to eval/results.md.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time

sys.path.insert(0, "src")

from agent import load_tools  # noqa: E402
from planner import build_plan  # noqa: E402

PLANNER_SCENARIOS = [
    {
        "id": "A1-budget-drop",
        # Budget ¥800 forces a drop: the first three matches cost ¥1500
        # (东京都美术馆 ¥0 + 国立西洋美术馆 ¥500 + 东京国立博物馆 ¥1000),
        # so the priciest (东京国立博物馆) must go first.
        "request": {"start_station": "上野", "tags": ["艺术", "历史"], "budget_jpy": 800, "people": 1, "max_spots": 3, "assume_rain": False},
        "checks": [
            ("total <= budget", lambda f: f["total_cost_jpy"] <= 800),
            ("most expensive dropped first", lambda f: f.get("dropped", [None])[0] == "东京国立博物馆"),
            ("free spots survive", lambda f: "东京都美术馆" in [s["name"] for s in f["selected"]]),
        ],
    },
    {
        "id": "A2-rain-indoor",
        "request": {"start_station": "新宿", "tags": ["自然", "艺术"], "budget_jpy": 100000, "people": 1, "max_spots": 3, "assume_rain": True},
        "checks": [
            ("rain mode on", lambda f: f["rainy"] is True),
            ("all selected indoor", lambda f: all("室内" in s.get("tags", []) for s in f["selected"])),
            ("at least one spot", lambda f: len(f["selected"]) >= 1),
        ],
    },
    {
        "id": "A3-no-rain-outdoor-ok",
        "request": {"start_station": "新宿", "tags": ["自然"], "budget_jpy": 100000, "people": 1, "max_spots": 2, "assume_rain": False},
        "checks": [
            ("outdoor spots allowed", lambda f: any("室内" not in s.get("tags", []) for s in f["selected"])),
            ("route minutes sane (<60 per leg)", lambda f: all(l["minutes"] < 60 for l in f["legs"])),
        ],
    },
    {
        "id": "A4-zero-budget-free-only",
        "request": {"start_station": "浅草", "tags": ["历史", "观光"], "budget_jpy": 0, "people": 2, "max_spots": 3, "assume_rain": False},
        "checks": [
            ("total == 0", lambda f: f["total_cost_jpy"] == 0),
            ("only free spots remain", lambda f: all(s.get("cost_jpy", 0) == 0 for s in f["selected"])),
        ],
    },
    {
        "id": "A5-two-people-budget",
        "request": {"start_station": "東京", "tags": ["展望", "艺术"], "budget_jpy": 5000, "people": 2, "max_spots": 3, "assume_rain": False},
        "checks": [
            ("group total <= budget", lambda f: f["total_cost_jpy"] <= 5000),
            ("group total is per-person x2", lambda f: f["total_cost_jpy"] % 2 == 0),
        ],
    },
]

LLM_QUESTIONS = [
    {"id": "B1-route", "q": "新宿から浅草まで電車でどう行くのが速いですか？", "tool": "find_rail_route", "truth_terms": ["23", "大江戸"]},
    {"id": "B2-spots", "q": "上野の近くで室内の観光スポットを教えてください", "tool": "search_spots", "truth_terms": ["国立博物"]},
    {"id": "B3-weather", "q": "東京の今日の天気を教えてください", "tool": "get_weather", "truth_terms": []},
]


async def main() -> None:
    skip_llm = "--skip-llm" in sys.argv
    tools = {t.name: t for t in await load_tools()}
    lines = ["# Evaluation results", ""]
    passed = total = 0

    lines.append("## Part A — planner scenarios (deterministic)")
    for sc in PLANNER_SCENARIOS:
        req = dict(sc["request"], thread_id=f"eval-{sc['id']}")
        final = await build_plan(tools, req)
        for name, fn in sc["checks"]:
            total += 1
            ok = bool(fn(final))
            passed += ok
            lines.append(f"- [{'PASS' if ok else 'FAIL'}] {sc['id']}: {name}")
    lines.append("")

    if not skip_llm:
        lines.append("## Part B — chat agent (Ollama qwen2.5:3b-instruct, live)")
        from agent import build_agent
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
                total += 1
                lines.append(f"- [FAIL] {item['id']}: run error: {type(exc).__name__}: {exc}")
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
            lines.append(f"- [{'PASS' if ok_tool else 'FAIL'}] {item['id']}: expected tool {item['tool']}, used {used} ({elapsed:.0f}s)")
            for term in item["truth_terms"]:
                total += 1
                ok = term in answer
                passed += ok
                lines.append(f"  - [{'PASS' if ok else 'FAIL'}] answer mentions '{term}'")
    lines.append("")
    lines.append(f"**Score: {passed}/{total} checks passed.**")
    out = "\n".join(lines)
    print(out)
    with open("eval/results.md", "w", encoding="utf-8") as f:
        f.write(out + "\n")


if __name__ == "__main__":
    asyncio.run(main())
