"""End-to-end tests: real MCP server (stdio) + LangGraph agent with a fake LLM.

The fake model is scripted to request one tool call, so the test verifies
the full chain — agent graph -> MCP client -> server subprocess -> tool ->
result back into the conversation — without needing a real LLM or network
(except the weather test, which hits Open-Meteo and is marked live).
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from agent import build_agent, load_tools  # noqa: E402


class ScriptedModel(BaseChatModel):
    """Returns a fixed tool call on the first turn, then a final answer."""

    tool_name: str = "search_spots"
    tool_args: dict = Field(default_factory=lambda: {"tag": "室内"})
    turns: int = 0

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedModel":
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


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


def test_tools_loaded_from_mcp_server():
    tools = run(load_tools())
    assert {t.name for t in tools} == {
        "get_weather",
        "plan_walk",
        "search_spots",
        "station_lines",
        "find_rail_route",
        "estimate_budget",
    }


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
    out = run(tools["search_spots"].ainvoke({"tag": "室内"}))
    text = out[0]["text"] if isinstance(out, list) else str(out)
    assert "teamLab Planets" in text and "东京国立博物馆" in text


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


# ---------- planner (StateGraph, deterministic) ----------

def test_planner_respects_budget():
    from planner import build_plan

    tools = {t.name: t for t in run(load_tools())}
    # With the curated tier-1 library, the first three matches from 上野 cost
    # exactly ¥1500, so no drop is needed — the budget invariant is what
    # matters here, plus the checkpointer round-trip.
    final = run(
        build_plan(
            tools,
            {
                "start_station": "上野",
                "tags": ["艺术", "历史"],
                "budget_jpy": 1500,
                "people": 1,
                "max_spots": 3,
                "assume_rain": False,
                "thread_id": "test-budget",
            },
        )
    )
    assert final["total_cost_jpy"] <= 1500, final["itinerary"]
    assert not final.get("dropped"), final["itinerary"]
    assert [s["name"] for s in final["selected"]] == ["东京都美术馆", "国立西洋美术馆", "东京国立博物馆"]
    assert final["total_cost_jpy"] == 1500
    snapshot = final["_app"].get_state(final["_config"])
    assert snapshot.values["itinerary"] == final["itinerary"]  # checkpointer persisted

    # Tighten the budget so a drop is forced: the priciest spot
    # (东京国立博物馆) must go first, and the plan must fit ¥800.
    tight = run(
        build_plan(
            tools,
            {
                "start_station": "上野",
                "tags": ["艺术", "历史"],
                "budget_jpy": 800,
                "people": 1,
                "max_spots": 3,
                "assume_rain": False,
                "thread_id": "test-budget-tight",
            },
        )
    )
    assert tight["total_cost_jpy"] <= 800, tight["itinerary"]
    assert tight.get("dropped", [None])[0] == "东京国立博物馆"
    assert "东京国立博物馆" not in [s["name"] for s in tight["selected"]]


def test_planner_rain_mode_prefers_indoor():
    from planner import build_plan

    tools = {t.name: t for t in run(load_tools())}
    final = run(
        build_plan(
            tools,
            {
                "start_station": "新宿",
                "tags": ["自然", "艺术"],
                "budget_jpy": 100000,
                "people": 1,
                "max_spots": 3,
                "assume_rain": True,
                "thread_id": "test-rain",
            },
        )
    )
    assert final["rainy"] is True
    assert all("室内" in s.get("tags", []) for s in final["selected"]), final["itinerary"]


def test_same_station_route_is_zero():
    async def run():
        tools = {tool.name: tool for tool in await load_tools()}
        out = await tools["find_rail_route"].ainvoke({"from_station": "上野", "to_station": "上野"})
        return json.loads(out[0]["text"])
    payload = asyncio.run(run())
    assert payload["total_minutes_approx"] == 0 and payload["transfers"] == 0


def test_timed_plan_respects_opening_hours():
    from planner import build_timed_plan
    async def run():
        tools = {tool.name: tool for tool in await load_tools()}
        return await build_timed_plan(tools, {
        "start_station": "上野", "tags": ["博物馆", "历史"], "budget_jpy": 2000,
        "people": 1, "max_spots": 3, "assume_rain": False,
            "start_time": "09:00", "thread_id": "test-timed",
        })
    out = asyncio.run(run())
    assert out["timeline"], out["text"]
    for item in out["timeline"]:
        assert item["travel_min"] >= 0
        start = item["visit"].split("-")[0]
        assert start >= "09:30" or item["name"] not in ("东京国立博物馆", "国立科学博物馆")
    assert out["total_cost_jpy"] <= 2000
