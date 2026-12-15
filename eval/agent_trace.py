"""Record an agent trace for the plan_day tool: question, tool calls, answer.

Runs the chat agent (Ollama qwen2.5:3b-instruct, as in Part B) on one
planning question and writes what happened, message by message, to
eval/traces/plan_day_<date>_<commit>.json. Nothing is scored or edited:
the file shows whether the model called plan_day, with which arguments,
what the tool returned and what it answered. It needs a local Ollama
server (see eval/PART_B_RERUN.md); without one it fails and writes
nothing. Never write or edit a trace by hand.

    python eval/agent_trace.py
    python eval/agent_trace.py --question "..."   # another question

The format (SCHEMA) is checked by validate(); tests run the same recorder
on a scripted fake model and validate its output.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import subprocess
import time

from travel_agent.paths import ROOT

SCHEMA = "travel-agent-trace/1"
MODEL = "qwen2.5:3b-instruct"
QUESTION = "八王子から出発して、自然の中を歩く日帰りプランを作ってください。予算は 3000 円、1 人です。"
OUT_DIR = ROOT / "eval" / "traces"
RESULT_CHARS = 4000  # tool results are long JSON; keep the start


def _commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001 — not a git checkout
        return "unknown"


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False)


def to_trace(messages: list, *, question: str, model: str, commit: str, elapsed_s: float,
             recorded_at: str) -> dict:
    """Turn the agent's message list into the trace dict."""
    steps = []
    for m in messages:
        kind = type(m).__name__
        if kind == "HumanMessage":
            continue
        if kind == "AIMessage":
            for call in getattr(m, "tool_calls", None) or []:
                steps.append({"type": "tool_call", "name": call["name"], "args": call["args"],
                              "id": call.get("id", "")})
            if m.content:
                steps.append({"type": "answer", "text": _text(m.content)})
        elif kind == "ToolMessage":
            text = _text(m.content)
            steps.append({"type": "tool_result", "name": getattr(m, "name", "") or "",
                          "id": getattr(m, "tool_call_id", "") or "",
                          "content": text[:RESULT_CHARS], "truncated": len(text) > RESULT_CHARS})
    return {"schema": SCHEMA, "model": model, "commit": commit, "recorded_at": recorded_at,
            "question": question, "elapsed_s": round(elapsed_s, 1), "steps": steps,
            "called_plan_day": any(s["type"] == "tool_call" and s["name"] == "plan_day" for s in steps)}


def validate(trace: dict) -> list[str]:
    """Problems with a trace (empty list = valid)."""
    problems = []
    for key, kind in (("schema", str), ("model", str), ("commit", str), ("recorded_at", str),
                      ("question", str), ("elapsed_s", (int, float)), ("steps", list),
                      ("called_plan_day", bool)):
        if not isinstance(trace.get(key), kind):
            problems.append(f"{key}: missing or not {kind}")
    if problems:
        return problems
    if trace["schema"] != SCHEMA:
        problems.append(f"schema {trace['schema']!r} != {SCHEMA!r}")
    try:
        dt.datetime.fromisoformat(trace["recorded_at"])
    except ValueError:
        problems.append("recorded_at is not ISO 8601")
    calls = {}
    for i, step in enumerate(trace["steps"]):
        kind = step.get("type")
        if kind == "tool_call":
            if not isinstance(step.get("name"), str) or not isinstance(step.get("args"), dict):
                problems.append(f"step {i}: tool_call needs name and args")
            calls[step.get("id")] = step.get("name")
        elif kind == "tool_result":
            if step.get("id") not in calls:
                problems.append(f"step {i}: tool_result without a preceding call")
            if not isinstance(step.get("content"), str):
                problems.append(f"step {i}: tool_result content must be text")
        elif kind == "answer":
            if not isinstance(step.get("text"), str):
                problems.append(f"step {i}: answer text must be text")
        else:
            problems.append(f"step {i}: unknown type {kind!r}")
    if not trace["steps"] or trace["steps"][-1].get("type") != "answer":
        problems.append("the last step must be the answer")
    called = any(s.get("type") == "tool_call" and s.get("name") == "plan_day" for s in trace["steps"])
    if called != trace["called_plan_day"]:
        problems.append("called_plan_day does not match the steps")
    return problems


async def record(model, question: str, model_name: str) -> dict:
    from travel_agent.agent import build_agent

    agent = await build_agent(model)
    t0 = time.time()
    result = await asyncio.wait_for(agent.ainvoke({"messages": [{"role": "user", "content": question}]}),
                                    timeout=420)
    return to_trace(result["messages"], question=question, model=model_name, commit=_commit(),
                    elapsed_s=time.time() - t0,
                    recorded_at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--question", default=QUESTION)
    args = ap.parse_args()
    from travel_agent.agent import local_ollama_no_proxy

    local_ollama_no_proxy()
    from langchain_ollama import ChatOllama

    trace = asyncio.run(record(ChatOllama(model=MODEL, temperature=0), args.question, MODEL))
    problems = validate(trace)
    if problems:
        raise SystemExit("invalid trace: " + "; ".join(problems))
    OUT_DIR.mkdir(exist_ok=True)
    path = OUT_DIR / f"plan_day_{trace['recorded_at'][:10]}_{trace['commit']}.json"
    path.write_text(json.dumps(trace, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{path.relative_to(ROOT)}: {len(trace['steps'])} steps, called plan_day: {trace['called_plan_day']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
