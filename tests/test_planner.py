"""Planner tests that run in-process: the weather tool is a thin wrapper
around the real live_server function with the HTTP call mocked, so the
live_server -> planner contract itself is exercised."""
import asyncio
import datetime
import json
from pathlib import Path

import pytest

from travel_agent import live_server, planner
from travel_agent import spots as catalogue
from travel_agent.planner import _parse_hours, build_plan, build_timed_plan
from travel_agent.rail_router import get_router

DATA = Path(__file__).resolve().parent.parent / "data"
TIER1 = json.loads((DATA / "spots.json").read_text(encoding="utf-8"))


class FnTool:
    """Mimics a langchain-mcp-adapters tool: ainvoke -> [{"type": "text", "text": json}]."""

    def __init__(self, fn):
        self.fn = fn

    async def ainvoke(self, args):
        return [{"type": "text", "text": json.dumps(self.fn(**args), ensure_ascii=False)}]


def _fake_open_meteo(precip):
    def fake_get_json(url, params=None, timeout=20):
        if "geocoding" in url:
            return {"results": [{"name": "Tokyo", "latitude": 35.69, "longitude": 139.69, "country": "Japan"}]}
        return {"daily": {"time": ["2026-12-14"], "temperature_2m_max": [12.0],
                          "temperature_2m_min": [3.0], "precipitation_probability_max": [precip]}}
    return fake_get_json


@pytest.fixture
def tools():
    return {"get_weather": FnTool(live_server.get_weather)}


BASE = {"start_station": "上野", "tags": ["art"], "budget_jpy": 3000, "people": 2,
        "max_spots": 3, "start_time": "09:30"}


def plan(**kw):
    return asyncio.run(build_plan({}, dict(BASE, **dict({"assume_rain": False}, **kw))))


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
        assert all("indoor" in s["tags"] for s in out["base_plan"]["selected"])


def test_weather_failure_falls_back_to_no_rain(tools, monkeypatch):
    def down(url, params=None, timeout=20):
        raise OSError("network unreachable")
    monkeypatch.setattr(live_server, "_get_json", down)
    out = asyncio.run(build_timed_plan(tools, dict(BASE, assume_rain=None)))
    assert out["base_plan"]["rainy"] is False
    assert "weather unavailable" in out["base_plan"]["weather_note"]


def test_every_tier1_hours_string_parses():
    # Regression: 明治神宫 "日出-日落" and 代代木公园 "全天" crashed the timed planner.
    for s in TIER1:
        assert _parse_hours(s["hours"]) is not None, (s["name"], s["hours"])


@pytest.mark.parametrize("bad", ["日出-日落", "全天", "", None, "9-17", "17:00-9:00", "9:00-25:00"])
def test_parse_hours_fails_safe(bad):
    assert _parse_hours(bad) is None


def test_harajuku_nature_plan_does_not_crash():
    final = plan(start_station="原宿", tags=["nature"])
    assert final["selected"], final["itinerary"]


@pytest.mark.parametrize("start_time", ["9", "", "25:00", "9:60", "abc", None])
def test_bad_start_time_is_a_request_error(start_time):
    with pytest.raises(planner.PlanRequestError):
        plan(start_time=start_time)


def test_start_time_without_leading_zero_is_accepted():
    assert plan(start_time="9:05")["itinerary"].startswith("日帰りプラン（上野 発 09:05")


def test_unknown_start_station_is_a_request_error():
    # Used to return an empty plan: every spot was silently dropped.
    with pytest.raises(planner.PlanRequestError, match="station not in network"):
        plan(start_station="XYZ")


def test_numbers_are_clamped():
    final = plan(people=500, max_spots=60, budget_jpy=-5)
    assert final["people"] == 9 and final["max_spots"] == 6 and final["budget_jpy"] == 0
    assert len(final["selected"]) <= 6


# ---------- budget ----------

def test_budget_drop_removes_the_most_expensive_paid_spot():
    # 国立西洋美術館 ¥500 + 東京都美術館 ¥0 + 東京国立博物館 ¥1000 = ¥1500 > ¥1200.
    final = plan(tags=["art", "history"], budget_jpy=1200, people=1)
    assert final["total_cost_jpy"] <= 1200, final["itinerary"]
    assert [d["name"] for d in final["dropped"]] == ["东京国立博物馆"]
    assert final["dropped"][0]["reason"] == "budget"
    assert "东京都美术馆" in [s["name"] for s in final["selected"]]


def test_spot_over_budget_on_its_own_is_never_a_candidate():
    # 東京国立博物館 (¥1000) cannot fit ¥800, so it is not scheduled and then
    # dropped: it never enters the candidate list.
    final = plan(tags=["art", "history"], budget_jpy=800, people=1)
    assert "东京国立博物馆" not in [c["name"] for c in final["candidates"]]
    assert not final["dropped"] and final["total_cost_jpy"] <= 800


def test_group_budget_counts_every_person():
    final = plan(tags=["viewpoint", "art"], start_station="東京", budget_jpy=5000, people=2)
    assert final["total_cost_jpy"] <= 5000
    per_person = sum(planner.visit_cost(s, leg["start"]) or 0 for s, leg in zip(final["selected"], final["legs"]))
    assert final["total_cost_jpy"] == 2 * per_person


def test_zero_budget_keeps_only_free_or_unpriced_spots():
    final = plan(start_station="浅草", tags=["history", "sightseeing"], budget_jpy=0, people=2)
    assert final["total_cost_jpy"] == 0
    assert all(not s.get("cost_jpy") for s in final["selected"])


# ---------- honesty: unknown prices and hours ----------

def test_tier2_spots_have_no_invented_price_or_hours():
    # Regression: OSM spots used to carry cost_jpy 0 and "0:00-24:00", so a
    # plan presented them as free and always open.
    tier2 = [s for s in catalogue.all_spots() if s["tier"] == 2]
    assert tier2
    assert all(s["cost_jpy"] is None and s["hours"] is None for s in tier2)


def test_only_free_outdoor_kinds_of_tier2_spot_are_plannable():
    kinds = {s["kind"] for s in catalogue.all_spots() if s["tier"] == 2 and s["plannable"]}
    assert kinds <= {"park", "shrine", "temple"}, kinds


@pytest.mark.parametrize("start,tags", [
    ("舞浜", ["sightseeing", "experience"]), ("多摩動物公園", ["sightseeing", "nature", "park"]),
    ("上野", ["sightseeing", "nature", "history", "museum"]), ("京王よみうりランド", ["sightseeing", "experience"]),
    ("葛西臨海公園", ["aquarium", "sightseeing", "nature"]),
])
def test_plans_never_include_venue_interiors(start, tags):
    # Regression: plans scheduled zoo enclosures (トラ, インドサイ), Disney
    # rides and museum exhibits as free stand-alone spots.
    final = plan(start_station=start, tags=tags, max_spots=6, budget_jpy=100000, people=1,
                 start_time="09:00")
    for s in final["selected"]:
        assert s["tier"] == 1 or s["kind"] in ("park", "shrine", "temple"), (s["name"], s.get("kind"))


def test_tier2_spot_is_shown_as_unverified_not_free():
    final = plan(start_station="京王片倉", tags=["shrine", "temple", "park"], budget_jpy=0, people=1)
    tier2 = [s for s in final["selected"] if s["tier"] == 2]
    assert tier2, final["itinerary"]
    assert "未確認" in final["itinerary"]
    out = asyncio.run(build_timed_plan({}, dict(BASE, start_station="京王片倉", tags=["shrine"],
                                                 budget_jpy=0, assume_rain=False)))
    assert any(t["cost_jpy"] is None and not t["hours_verified"] for t in out["timeline"])


def test_budget_tool_does_not_count_unknown_prices_as_free():
    from travel_agent import local_server
    out = local_server.estimate_budget([{"name": "a", "cost_jpy": 500}, {"name": "b", "cost_jpy": None}], 2)
    assert out["total_group_jpy"] == 1000 and out["unknown_items"] == ["b"]


# ---------- hours and the clock ----------

def test_every_visit_fits_the_opening_hours():
    for start in ("05:30", "09:00", "15:30"):
        final = plan(tags=["museum", "history", "art"], start_time=start, max_spots=6)
        for leg, s in zip(final["legs"], final["selected"]):
            lo, hi = planner.spot_hours(s, datetime.date.fromisoformat(final["date"]))
            assert lo <= leg["start"] and leg["end"] <= hi, (s["name"], leg)
            assert leg["wait"] <= planner.MAX_WAIT_MIN


def test_rail_hops_wait_for_the_first_train():
    # Regression: a 04:00 start rode the train at 04:06.
    final = plan(start_station="新宿", tags=["nature"], start_time="04:00", max_spots=1)
    leg = final["legs"][0]
    assert leg["route"] is not None and leg["arrive"] >= planner.RAIL_FIRST_MIN + leg["minutes"]


def test_travel_includes_the_walk_from_the_station():
    final = plan(tags=["art"], max_spots=3)
    for leg in final["legs"]:
        ride = round(leg["route"]["total_minutes_approx"]) if leg["route"] else 0
        assert leg["minutes"] == ride + leg["walk_min"]


def test_plan_text_is_localised():
    en = plan(lang="en")["itinerary"]
    assert en.startswith("Day plan (from 上野 at 09:30, 2 people)")
    assert "日帰り" not in en


def test_plan_state_has_no_checkpointer_artifacts():
    final = plan()
    assert "_app" not in final and "_config" not in final


def test_rain_mode_keeps_only_indoor_spots():
    final = plan(start_station="新宿", tags=["nature", "art"], budget_jpy=100000, people=1,
                 assume_rain=True)
    assert final["rainy"] is True and final["selected"]
    assert all("indoor" in s["tags"] for s in final["selected"]), final["itinerary"]


# ---------- last entry and time-of-day prices ----------

def test_visit_never_starts_after_the_last_entry():
    # Regression: SHIBUYA SKY (last entry 21:20, closes 22:30) was scheduled
    # at 21:30 because only closing time minus the stay was checked.
    sky = next(s for s in TIER1 if s["name"] == "涩谷SKY")
    lo, hi = planner.spot_hours(sky)
    assert planner.latest_start(sky, (lo, hi)) == 21 * 60 + 20
    final = plan(start_station="渋谷", tags=["viewpoint"], start_time="21:15", max_spots=1,
                 budget_jpy=100000, people=1)
    for leg, s in zip(final["legs"], final["selected"]):
        if s["name"] == "涩谷SKY":
            assert leg["start"] <= 21 * 60 + 20


def test_time_of_day_price_is_charged_by_visit_start():
    sky = next(s for s in TIER1 if s["name"] == "涩谷SKY")
    assert planner.visit_cost(sky, 14 * 60 + 59) == 2700
    assert planner.visit_cost(sky, 15 * 60) == 3400
    final = plan(start_station="渋谷", tags=["viewpoint"], start_time="16:00", max_spots=1,
                 budget_jpy=100000, people=2)
    assert final["selected"][0]["name"] == "涩谷SKY", final["itinerary"]
    assert final["total_cost_jpy"] == 2 * 3400


def test_english_title_uses_the_singular_for_one_person():
    assert plan(lang="en", people=1)["itinerary"].startswith("Day plan (from 上野 at 09:30, 1 person)")


def _spot(name):
    return next(s for s in catalogue.all_spots() if s["name_ja"] == name)


def test_weekly_closures_seasons_and_late_days():
    import datetime as dt

    monday, tuesday, friday = dt.date(2026, 12, 14), dt.date(2026, 12, 15), dt.date(2026, 12, 18)
    nmwa = _spot("国立西洋美術館")
    assert planner.spot_hours(nmwa, monday) is None                   # closed Mondays
    assert planner.spot_hours(nmwa, friday) == (9 * 60 + 30, 20 * 60)  # late on Fridays
    assert planner.spot_hours(_spot("森美術館"), tuesday)[1] == 17 * 60  # Tuesdays to 17:00
    assert planner.spot_hours(_spot("浅草寺"), monday)[0] == 6 * 60 + 30  # winter opening
    assert planner.spot_hours(_spot("日本科学未来館"), friday) is None  # closed for works to 2027-04-22


def test_a_monday_plan_skips_monday_closed_museums():
    # Regression: closing days were not modelled at all.
    final = plan(start_station="上野", tags=["art", "museum"], date="2026-12-14", max_spots=4, budget_jpy=10000)
    assert final["selected"]
    for s in final["selected"]:
        assert "mon" not in (s.get("closed_days") or []), s["name_ja"]


def test_bad_date_is_a_request_error():
    with pytest.raises(planner.PlanRequestError):
        plan(date="2026-13-01")


# Plan quality as a whole is scored by eval/plan_golden.py (dev and
# held-out cases); the tests below pin the parts of the objective. Start /
# tag pairs in the held-out set are not used here.


def test_a_good_local_spot_beats_a_distant_famous_one():
    # Regression: 大宮 + parks was 飛鳥山 (30 min) first, then central Tokyo;
    # then 大宮公園 alone (it was missing from the catalogue, see
    # tests/test_relation_parks.py).
    final = plan(start_station="大宮", tags=["park"], budget_jpy=0, people=1, max_spots=5)
    assert final["selected"][0]["name_ja"] == "大宮公園"
    assert not {s["station"] for s in final["selected"]} & {"王子", "上野", "日比谷"}
    assert len(final["selected"]) >= 3, [s["name_ja"] for s in final["selected"]]


def test_value_model():
    tier1 = {"tier": 1, "tags": ["park"]}
    stub = {"tier": 2, "tags": ["temple"], "name_ja": "a", "name_en": "a", "desc_source": "Wikipedia"}
    known = dict(stub, wiki_views=9_000)
    bare = {"tier": 2, "tags": ["temple"], "name_ja": "b", "name_en": "b"}
    assert planner.popularity(tier1) == planner.CURATED_VALUE
    assert planner.popularity(bare) < planner.popularity(stub) < planner.popularity(known)
    assert planner.fame({}) == planner.fame({"wiki_views": 900}) == 0
    assert planner.fame({"wiki_views": 10_000}) == 0.5 and planner.fame({"wiki_views": 300_000}) == 1
    big = dict(bare, tags=["park"], park_m2=1_000_000)
    small = dict(big, park_m2=10_000)
    assert planner.popularity(small) == planner.OSM_VALUE
    assert planner.popularity(big) == planner.OSM_VALUE + planner.PARK_AREA_VALUE
    # Relevance: a secondary tag is worth a little less; repeats less again.
    mall = {"tier": 1, "tags": ["shopping", "aquarium"]}
    aquarium = {"tier": 1, "tags": ["aquarium"]}
    assert planner.value(aquarium, ["aquarium"], []) > planner.value(mall, ["aquarium"], [])
    assert planner.value(aquarium, ["aquarium"], [mall]) < planner.value(aquarium, ["aquarium"], [])


def test_fame_counts_less_the_further_away_it_is():
    known = {"tier": 1, "tags": ["shrine"], "wiki_views": 100_000}
    unknown = {"tier": 1, "tags": ["shrine"]}
    half = planner.popularity(known, planner.LOCAL_MIN) - planner.CURATED_VALUE
    assert half == planner.FAME_VALUE / 2
    assert planner.popularity(unknown, 60) == planner.popularity(unknown) == planner.CURATED_VALUE


@pytest.mark.parametrize("start,tag,max_spots,sight", [
    ("西新井", "temple", 5, "西新井大師"), ("亀戸", "shrine", 3, "亀戸天神社"), ("若林", "shrine", 3, "松陰神社"),
    ("調布", "temple", 3, "深大寺"), ("新宿三丁目", "garden", 3, "新宿御苑")])
def test_a_well_known_sight_near_the_start_is_not_lost_to_famous_ones_far_away(start, tag, max_spots, sight):
    # Regression: 亀戸 + shrine gave 神田明神, 東京大神宮, 靖國神社, and 西新井 +
    # temple 浅草寺 and others, for having more Wikipedia language editions.
    got = [s["name_ja"] for s in plan(start_station=start, tags=[tag], max_spots=max_spots)["selected"]]
    assert sight in got


def test_a_place_closed_to_visitors_is_not_planned():
    # Regression: 桜田門 + shrine started with 宮中三殿, inside the palace.
    got = [s["name_ja"] for s in plan(start_station="桜田門", tags=["shrine"])["selected"]]
    assert got and "宮中三殿" not in got


def test_curated_sights_are_not_all_worth_the_same():
    # Regression: every tier-1 spot was worth 70 and 外濠公園 66, so 新宿 +
    # garden left out 新宿御苑 for whatever was a minute nearer.
    flagships, others = [[planner.popularity(_spot(n)) for n in names] for names in (
        ("新宿御苑", "明治神宮"), ("千鳥ヶ淵", "目黒川沿岸", "ミヤシタパーク"))]
    assert min(flagships) > 1.2 * max(others), (flagships, others)


def test_the_value_of_a_set_of_visits_does_not_depend_on_their_order():
    # Regression: 深大寺 as the third temple of the day counted 0.72 of its value.
    flagship = {"tier": 1, "tags": ["temple"], "wiki_views": 40_000}
    small = {"tier": 2, "tags": ["temple"], "name_ja": "a"}
    tags = ["temple"]
    assert planner.visits_value([flagship, small, small], tags) == planner.visits_value([small, small, flagship], tags)
    late = planner.value(flagship, tags, [small, small])
    assert late > planner.popularity(flagship) - planner.popularity(small) * 0.6


def test_travel_cost_grows_faster_than_the_minutes():
    assert planner.travel_cost(0) == 0
    assert planner.travel_cost(40) > 2 * planner.travel_cost(20)


def test_a_stop_worth_less_than_the_trip_is_not_added():
    near, far = 5, 60
    tier1 = {"tier": 1, "tags": ["park"]}
    assert planner.gain(tier1, ["park"], [], near, 0) > 0
    assert planner.gain(tier1, ["park"], [], far, 0) < 0


def test_per_exhibition_price_is_unknown_not_free(monkeypatch):
    # Regression: 国立新美術館 (cost None: free building, ticketed shows)
    # counted ¥0 toward the budget and was offered in a free-only plan.
    nact = _spot("国立新美術館")
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [nact])
    final = plan(start_station="乃木坂", tags=["art"], budget_jpy=3000, people=1)
    assert [s["name_ja"] for s in final["selected"]] == ["国立新美術館"]
    assert final["total_cost_jpy"] == 0 and [u["name_ja"] for u in final["unpriced"]] == ["国立新美術館"]
    assert "料金未定 1 件（国立新美術館）" in final["itinerary"]
    assert plan(start_station="乃木坂", tags=["art"], budget_jpy=0, people=1)["selected"] == []


def test_budget_counts_the_top_of_a_price_range_and_walk_up_prices(monkeypatch):
    sunshine, sky = _spot("サンシャイン水族館"), _spot("東京スカイツリー")
    assert planner.budget_cost(sunshine, 600) == 3200 and planner.visit_cost(sunshine, 600) == 2600
    assert planner.visit_cost(sky, 600) == 2300  # at the counter; online in advance from ¥1,800
    assert "500" in sky["price_note"]["en"]
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [sunshine])
    final = plan(start_station="池袋", tags=["aquarium"], budget_jpy=10000, people=2)
    assert final["total_cost_jpy"] == 6400
    assert "¥2600-3200 pp" in plan(start_station="池袋", tags=["aquarium"], budget_jpy=10000, people=2,
                                   lang="en")["itinerary"]


def test_the_official_bus_is_used_where_it_beats_the_walk():
    # Regression: 深大寺 counted as a 29-minute walk from 調布; its own site
    # gives a 15-minute bus to a stop 1 minute away.
    jindaiji, asakusa = _spot("深大寺"), _spot("浅草寺")
    assert planner._access_min(jindaiji) == planner.BUS_WAIT_MIN + 15 + 1
    assert planner._access_min(asakusa) == planner._walk_min(catalogue.walk_m(asakusa))
    near = dict(jindaiji, walk_m_from_station=200)
    assert planner._access_min(near) == planner._walk_min(200)  # never a bus for a short walk


def empty(**kw):
    final = plan(**{"people": 2, "budget_jpy": 2000, **kw})
    assert final["selected"] == []
    return final


def test_an_empty_plan_says_why():
    # Regression: 上野 + museums on a Monday was an empty page with no reason.
    final = empty(start_station="上野", tags=["museum"], date="2026-12-14", budget_jpy=1200)
    reasons = {r["code"]: r for r in final["empty_reason"]["reasons"]}
    assert reasons["closed"]["count"] >= 10 and reasons["over_budget"]["count"] >= 1
    assert "国立西洋美術館" in [e["name_ja"] for e in reasons["closed"]["examples"]]
    text = final["empty_reason"]["text"]
    assert "2026-12-14（月）は休み" in text["ja"] and "予算 ¥1200 を超える" in text["ja"]
    assert "（周一）休息" in text["zh"] and "超出预算" in text["zh"]
    assert "Closed on 2026-12-14 (Mon)" in text["en"] and "over the ¥1200 budget" in text["en"]
    assert text["ja"] in final["itinerary"]


def test_empty_plan_reasons_cover_hours_budget_and_price(monkeypatch):
    late = empty(start_station="上野", tags=["museum"], start_time="21:30", budget_jpy=9000, date="2026-12-16")
    assert {r["code"] for r in late["empty_reason"]["reasons"]} >= {"hours", "closed"}
    nact = _spot("国立新美術館")
    free = planner.empty_reason({"start_station": "乃木坂", "tags": ["art"], "budget_jpy": 0, "people": 1,
                                 "start_time": "10:00", "date": "2026-12-16", "candidates": []})
    assert nact["cost_jpy"] is None and "price_unknown" in [r["code"] for r in free["reasons"]]
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [_spot("東京スカイツリー")])
    dear = empty(start_station="押上", tags=["viewpoint"], budget_jpy=500)
    assert [r["code"] for r in dear["empty_reason"]["reasons"]] == ["over_budget"]
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [])
    assert "登録されていません" in empty(start_station="押上", tags=["viewpoint"])["empty_reason"]["text"]["ja"]


def test_a_plan_with_stops_has_no_empty_reason():
    assert plan(tags=["art"])["empty_reason"] is None


def _names(**req):
    return [s["name_ja"] for s in plan(budget_jpy=5000, people=1, date="2026-12-16", **req)["selected"]]


def test_flagship_sights_are_not_dropped_for_nearer_ones():
    # Regression: every tier-1 spot was worth the same, so the shortest trip
    # decided (docs/ranking.md). Reviewer's cases, then the dev misses.
    got = _names(start_station="新宿", tags=["garden", "nature"], max_spots=3)
    assert {"新宿御苑", "明治神宮"} <= set(got), got
    for n in (2, 3):
        got = _names(start_station="新宿御苑前", tags=["park", "garden"], max_spots=n)
        assert "新宿御苑" in got, got
        got = _names(start_station="調布", tags=["temple", "nature"], max_spots=n)
        assert "深大寺" in got, got
    assert {"国立新美術館", "森美術館"} & set(_names(start_station="六本木", tags=["art"], max_spots=2))
    assert "新宿御苑" in _names(start_station="新宿", tags=["park"], max_spots=3)


def test_nearby_spots_with_different_stations_are_walked_between():
    # Regression: 森美術館 to 国立新美術館 was priced as a 24-minute train trip.
    mori, nact = _spot("森美術館"), _spot("国立新美術館")
    assert mori["station"] != nact["station"]
    reach = get_router().minutes_from(mori["station"])
    assert planner._hop_minutes(mori, mori["station"], nact, reach) <= 15
    reach = get_router().minutes_from("六本木")
    assert planner._hop_minutes(None, "六本木", nact, reach) <= 12
