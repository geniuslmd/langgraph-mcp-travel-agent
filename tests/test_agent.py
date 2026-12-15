"""End-to-end tests: real MCP server (stdio) + LangGraph agent with a fake LLM.

The fake model is scripted to request one tool call, so the test verifies
the full chain — agent graph -> MCP client -> server subprocess -> tool ->
result back into the conversation — without needing a real LLM or network
(except the weather test, which hits Open-Meteo and is marked live).
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from travel_agent.agent import build_agent, load_tools


class ScriptedModel(BaseChatModel):
    """Returns a fixed tool call on the first turn, then a final answer."""

    tool_name: str = "search_spots"
    tool_args: dict = Field(default_factory=lambda: {"tag": "indoor"})
    turns: int = 0

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:
        # The script is fixed; tool binding is a no-op for the fake model.
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.turns += 1
        if self.turns == 1:
            msg = AIMessage(
                content="",
                tool_calls=[
                    {"name": self.tool_name, "args": self.tool_args, "id": "call_1"}
                ],
            )
        else:
            last = messages[-1]
            msg = AIMessage(content=f"Tool said: {last.content}")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"


# One loop for the module: the MCP tools loaded by one test are reused by
# others and stay bound to it. asyncio.get_event_loop() failed whenever an
# earlier test module had closed the default loop (asyncio.run).
_LOOP = asyncio.new_event_loop()


def run(coro):
    return _LOOP.run_until_complete(coro)


def test_tools_loaded_from_mcp_server():
    tools = run(load_tools())
    assert {t.name for t in tools} == {
        "get_weather",
        "plan_walk",
        "search_spots",
        "station_lines",
        "find_rail_route",
        "estimate_budget",
        "plan_day",
    }


def test_plan_day_tool_returns_the_planners_plan():
    tools = {t.name: t for t in run(load_tools())}
    out = run(tools["plan_day"].ainvoke({"start_station": "八王子", "tags": ["nature"], "budget_jpy": 0,
                                          "date": "2026-12-16", "weather": "sun"}))
    out = json.loads(out) if isinstance(out, str) else out
    if isinstance(out, list):  # MCP content blocks
        out = json.loads(out[0]["text"] if isinstance(out[0], dict) else out[0].text)
    # The tool returns the planner's own plan (which plan is good is scored
    # by eval/plan_golden.py, not here).
    from travel_agent.planner import build_timed_plan

    direct = run(build_timed_plan({}, {"start_station": "八王子", "tags": ["nature"], "budget_jpy": 0,
                                       "date": "2026-12-16", "assume_rain": False}))
    names = [t["name_ja"] for t in direct["timeline"]]
    assert names and [t["name_ja"] for t in out["timeline"]] == names
    assert out["request"]["date"] == "2026-12-16" and names[0] in out["text"]
    bad = run(tools["plan_day"].ainvoke({"start_station": "ノー駅", "tags": ["nature"], "weather": "sun"}))
    assert "error" in (bad if isinstance(bad, str) else json.dumps(bad, ensure_ascii=False))


def test_plan_day_tool_says_why_a_plan_is_empty():
    tools = {t.name: t for t in run(load_tools())}
    out = run(tools["plan_day"].ainvoke({"start_station": "上野", "tags": ["museum"], "budget_jpy": 1200,
                                         "people": 2, "date": "2026-12-14", "weather": "sun", "lang": "en"}))
    text = out if isinstance(out, str) else out[0]["text"] if isinstance(out[0], dict) else out[0].text
    payload = json.loads(text)
    assert payload["timeline"] == []
    assert payload["empty_reason"]["reasons"][0]["code"] == "closed"
    assert "周一" in payload["empty_reason"]["text"]["zh"]


def test_find_rail_route_shinjuku_to_asakusa():
    tools = {t.name: t for t in run(load_tools())}
    out = run(tools["find_rail_route"].ainvoke({"from_station": "新宿", "to_station": "浅草"}))
    text = out[0]["text"] if isinstance(out, list) else str(out)
    assert '"error"' not in text
    assert '"legs"' in text and '"total_minutes_approx"' in text


def test_find_rail_route_yamanote_direct():
    # 新宿 -> 原宿 is two Yamanote stops; nothing beats the direct ride.
    tools = {t.name: t for t in run(load_tools())}
    out = run(tools["find_rail_route"].ainvoke({"from_station": "新宿", "to_station": "原宿"}))
    text = out[0]["text"] if isinstance(out, list) else str(out)
    assert '"transfers": 0' in text and "JR山手線" in text


def test_rail_route_accuracy_audit():
    # OD-pair audit against published timetable values (checked 2026-12).
    # Tolerances allow per-hop averaging, but catch dataset-level errors
    # (a wrong per-line hop average showed up here as a 2x error before).
    import json as _json

    tools = {t.name: t for t in run(load_tools())}

    def total(a: str, b: str) -> tuple[int, str]:
        out = run(tools["find_rail_route"].ainvoke({"from_station": a, "to_station": b}))
        text = out[0]["text"] if isinstance(out, list) else str(out)
        payload = _json.loads(text[text.index("{") :])
        lines = "+".join(leg["line"] for leg in payload["legs"])
        return payload["total_minutes_approx"], lines

    t, lines = total("新宿", "東京")
    assert "JR中央線" in lines and 12 <= t <= 16, (t, lines)  # timetable: ~14
    t, _ = total("池袋", "東京")
    assert 13 <= t <= 19, t  # Marunouchi timetable: ~16-17
    t, lines = total("渋谷", "浅草")
    assert lines == "東京メトロ銀座線" and 29 <= t <= 37, (t, lines)  # Ginza line timetable: ~31-34
    t, _ = total("上野", "浅草")
    assert 5 <= t <= 9, t  # Ginza line timetable: ~6-7
    # Computed (non-audited) lines: all-stop hop estimates minus an
    # approximate express saving (rail_router.EXPRESS_SAVING_MIN). Ranges
    # span the local and rapid/express timetable values.
    t, lines = total("新宿", "三鷹")
    assert lines == "JR中央線" and 14 <= t <= 23, (t, lines)  # rapid ~15-18, local ~21
    t, lines = total("渋谷", "吉祥寺")
    assert lines == "京王電鉄井の頭線" and 15 <= t <= 26, (t, lines)  # express ~17, local ~23
    t, lines = total("新宿", "調布")
    assert lines == "京王電鉄京王線" and 15 <= t <= 30, (t, lines)  # express ~16-18, local ~28


def test_find_rail_route_prefers_faster_transfer():
    # 新宿 -> 上野: the router must beat the 34-minute Yamanote half-loop
    # (it currently finds JR中央線 + JR東北線 via 神田 at ~21 min). Asserting the *property*
    # (faster than the direct loop), not one hard-coded path.
    tools = {t.name: t for t in run(load_tools())}
    out = run(tools["find_rail_route"].ainvoke({"from_station": "新宿", "to_station": "上野"}))
    text = out[0]["text"] if isinstance(out, list) else str(out)
    import json as _json

    payload = _json.loads(text[text.index("{") :])
    assert payload["total_minutes_approx"] < 34


def test_search_spots_indoor():
    tools = {t.name: t for t in run(load_tools())}
    out = run(tools["search_spots"].ainvoke({"tag": "indoor", "area": "上野"}))
    payload = json.loads(out[0]["text"])
    assert "东京国立博物馆" in [s["name_zh"] for s in payload["spots"]]
    # Regression: the tool returned every match (thousands of OSM spots,
    # megabytes of JSON) to the LLM; now a page of slim records.
    out = run(tools["search_spots"].ainvoke({"tag": "indoor"}))
    payload = json.loads(out[0]["text"])
    assert payload["returned"] == 10 < payload["count"]
    assert all("desc_ja" not in s for s in payload["spots"])


def test_estimate_budget_math():
    tools = {t.name: t for t in run(load_tools())}
    out = run(
        tools["estimate_budget"].ainvoke(
            {"items": [{"name": "a", "cost_jpy": 2100}, {"name": "b", "cost_jpy": 1000}], "people": 2}
        )
    )
    text = out[0]["text"] if isinstance(out, list) else str(out)
    assert '"total_per_person_jpy": 3100' in text and '"total_group_jpy": 6200' in text


def test_agent_calls_mcp_tool_end_to_end():
    agent = run(build_agent(ScriptedModel()))
    result = run(agent.ainvoke({"messages": [{"role": "user", "content": "推荐室内景点"}]}))
    kinds = [type(m).__name__ for m in result["messages"]]
    assert "ToolMessage" in kinds, f"no tool round-trip in {kinds}"
    final = result["messages"][-1].content
    assert "teamLab" in final  # the real MCP tool result flowed back to the model


@pytest.mark.live
def test_weather_live():
    tools = {t.name: t for t in run(load_tools())}
    out = run(tools["get_weather"].ainvoke({"city": "Tokyo", "days": 2}))
    text = out[0]["text"] if isinstance(out, list) else str(out)
    assert "Tokyo" in text and "temp_max_c" in text


@pytest.mark.live
def test_plan_walk_live():
    # 浅草寺 -> 东京晴空塔 is roughly 1.5-2 km on real streets.
    tools = {t.name: t for t in run(load_tools())}
    out = run(tools["plan_walk"].ainvoke({"from_spot": "浅草寺", "to_spot": "东京晴空塔"}))
    text = out[0]["text"] if isinstance(out, list) else str(out)
    assert '"distance_km"' in text and '"error"' not in text


def test_same_station_route_is_zero():
    async def run():
        tools = {tool.name: tool for tool in await load_tools()}
        out = await tools["find_rail_route"].ainvoke({"from_station": "上野", "to_station": "上野"})
        return json.loads(out[0]["text"])
    payload = asyncio.run(run())
    assert payload["total_minutes_approx"] == 0 and payload["transfers"] == 0


def test_importing_the_agent_leaves_no_proxy_alone():
    # Regression: agent.py replaced NO_PROXY at import, for every importer.
    import os
    import subprocess
    import sys

    env = dict(os.environ, NO_PROXY="example.internal", no_proxy="example.internal")
    out = subprocess.run([sys.executable, "-c", "import os, travel_agent.agent; print(os.environ['NO_PROXY'])"],
                         env=env, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "example.internal"


def test_agent_trace_recorder_output_validates():
    # The recorder used for the real Ollama run (eval/agent_trace.py), run on
    # the scripted fake model with the real MCP servers. Validates the format
    # only; this is not a recorded model run and is not written to eval/.
    from eval import agent_trace

    model = ScriptedModel(tool_name="plan_day",
                          tool_args={"start_station": "八王子", "tags": ["hiking"], "budget_jpy": 3000,
                                     "date": "2026-12-16", "weather": "sun"})
    trace = asyncio.run(agent_trace.record(model, agent_trace.QUESTION, "scripted-fake"))
    assert agent_trace.validate(trace) == []
    assert trace["called_plan_day"] is True and trace["model"] == "scripted-fake"
    kinds = [s["type"] for s in trace["steps"]]
    assert kinds == ["tool_call", "tool_result", "answer"]
    assert "高尾山" in trace["steps"][1]["content"]
    json.dumps(trace, ensure_ascii=False)  # serialisable as written
    broken = dict(trace, steps=trace["steps"][:2])
    assert "the last step must be the answer" in agent_trace.validate(broken)
