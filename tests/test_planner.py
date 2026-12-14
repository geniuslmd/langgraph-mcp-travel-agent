"""Planner tests that run in-process: the MCP tools are replaced by thin
wrappers around the real server functions, with the weather HTTP call
mocked, so the live_server -> planner contract itself is exercised."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import live_server  # noqa: E402
import local_server  # noqa: E402
from planner import _parse_hours, build_plan, build_timed_plan  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "data"


class FnTool:
    """Mimics a langchain-mcp-adapters tool: ainvoke -> [{"type": "text", "text": json}]."""

    def __init__(self, fn):
        self.fn = fn

    async def ainvoke(self, args):
        return [{"type": "text", "text": json.dumps(self.fn(**args), ensure_ascii=False)}]


def _fake_open_meteo(precip):
    def fake_get_json(url, params=None):
        if "geocoding" in url:
            return {"results": [{"name": "Tokyo", "latitude": 35.69, "longitude": 139.69, "country": "Japan"}]}
        return {"daily": {"time": ["2026-12-14"], "temperature_2m_max": [12.0],
                          "temperature_2m_min": [3.0], "precipitation_probability_max": [precip]}}
    return fake_get_json


@pytest.fixture
def tools():
    return {"get_weather": FnTool(live_server.get_weather),
            "search_spots": FnTool(local_server.search_spots),
            "estimate_budget": FnTool(local_server.estimate_budget)}


BASE = {"start_station": "上野", "tags": ["艺术"], "budget_jpy": 3000, "people": 2,
        "max_spots": 3, "start_time": "09:30"}


@pytest.mark.parametrize("precip,rainy", [(80, True), (10, False)])
def test_auto_weather_uses_the_live_server_payload(tools, monkeypatch, precip, rainy):
    # Regression: the planner read "precipitation_probability_max" and
    # "condition", which get_weather never returns -> every plan with the
    # web form's default weather=auto crashed with KeyError.
    monkeypatch.setattr(live_server, "_get_json", _fake_open_meteo(precip))
    out = asyncio.run(build_timed_plan(tools, dict(BASE, assume_rain=None)))
    assert out["base_plan"]["rainy"] is rainy
    assert f"precip {precip}%" in out["base_plan"]["weather_note"]
    if rainy:
        assert all("室内" in s["tags"] for s in out["base_plan"]["selected"])


def test_weather_failure_falls_back_to_no_rain(tools, monkeypatch):
    def down(url, params=None):
        raise OSError("network unreachable")
    monkeypatch.setattr(live_server, "_get_json", down)
    out = asyncio.run(build_timed_plan(tools, dict(BASE, assume_rain=None)))
    assert out["base_plan"]["rainy"] is False
    assert "weather unavailable" in out["base_plan"]["weather_note"]


def test_every_spot_hours_string_parses():
    # Regression: 明治神宫 "日出-日落" and 代代木公园 "全天" crashed the timed
    # planner. Tier-2 indoor spots have "" (unknown) by design and are
    # excluded from timed plans before this point.
    for name in ("spots.json", "spots_extended.json"):
        for s in json.loads((DATA / name).read_text(encoding="utf-8")):
            if s.get("tier") == 2 and s["hours"] == "":
                continue
            assert _parse_hours(s["hours"]) is not None, (name, s["name"], s["hours"])


@pytest.mark.parametrize("bad", ["日出-日落", "全天", "", "9-17", "17:00-9:00", "9:00-25:00"])
def test_parse_hours_fails_safe(bad):
    assert _parse_hours(bad) is None


def test_harajuku_nature_plan_does_not_crash(tools):
    out = asyncio.run(build_timed_plan(tools, dict(BASE, start_station="原宿", tags=["自然"],
                                                   assume_rain=False)))
    names = [t["name"] for t in out["timeline"]] + [d["name"] for d in out["dropped_for_time"]]
    assert names, out["text"]


@pytest.mark.parametrize("start_time", ["9", "", "25:00", "9:60", "abc", None])
def test_bad_start_time_is_a_request_error(tools, start_time):
    with pytest.raises(Exception):
        asyncio.run(build_timed_plan(tools, dict(BASE, assume_rain=False, start_time=start_time)))


def test_start_time_without_leading_zero_is_accepted(tools):
    out = asyncio.run(build_timed_plan(tools, dict(BASE, assume_rain=False, start_time="9:05")))
    assert out["text"].startswith("定时行程（09:05")


def test_unknown_start_station_is_a_request_error(tools):
    # Used to return an empty plan: every spot was silently dropped.
    with pytest.raises(Exception, match="station not in network"):
        asyncio.run(build_plan(tools, dict(BASE, start_station="XYZ", assume_rain=False)))


def test_numbers_are_clamped(tools):
    out = asyncio.run(build_timed_plan(tools, dict(BASE, assume_rain=False, people=500,
                                                   max_spots=60, budget_jpy=-5)))
    plan = out["base_plan"]
    assert plan["people"] == 9 and plan["max_spots"] == 6 and plan["budget_jpy"] == 0
    assert len(plan["selected"]) <= 6
