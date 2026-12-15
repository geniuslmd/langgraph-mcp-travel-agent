"""Web UI: escaping, validation and error pages (no MCP subprocesses:
the tools are in-process wrappers around the real server functions)."""
import asyncio
import re
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from travel_agent import live_server
from travel_agent import spots as catalogue
from travel_agent.paths import ROOT
from travel_agent.rail_router import get_router
from travel_agent.web import app as web_app

XSS = "<script>alert(1)</script>"


@pytest.fixture
def client(monkeypatch):
    def fake_get_json(url, params=None, timeout=20):
        if "geocoding" in url:
            return {"results": [{"name": "Tokyo", "latitude": 35.69, "longitude": 139.69}]}
        return {"daily": {"time": ["2026-12-14"], "temperature_2m_max": [12.0],
                          "temperature_2m_min": [3.0], "precipitation_probability_max": [20]}}
    monkeypatch.setattr(live_server, "_get_json", fake_get_json)
    monkeypatch.setitem(web_app._state, "tools", {"get_weather": live_server.CachedWeather()})
    monkeypatch.setitem(web_app._state, "stations", get_router().stations)
    monkeypatch.setitem(web_app._state, "tags", web_app.known_tags())
    monkeypatch.setattr(web_app, "_limiter", web_app._RateLimiter(1000, 60, 100))
    # No `with`: the lifespan hook does not run; the fixture sets the state.
    return TestClient(web_app.app, raise_server_exceptions=False)


def test_default_form_plan_with_auto_weather_succeeds(client):
    # The form's defaults: rain=auto. This used to be a 500 on every plan.
    r = client.post("/plan", data={"start_station": "上野", "tags": "art", "rain": "auto",
                                   "start_time": "09:30", "budget": "3000", "people": "2",
                                   "max_spots": "3"})
    assert r.status_code == 200, r.text[:500]
    assert "上野" in r.text


def test_harajuku_nature_plan_succeeds(client):
    r = client.post("/plan", data={"start_station": "原宿", "tags": "nature", "rain": "sun"})
    assert r.status_code == 200, r.text[:500]


@pytest.mark.parametrize("field", ["start_station", "start_time"])
def test_plan_inputs_are_escaped(client, field):
    data = {"start_station": "上野", "tags": "art", "rain": "sun", "start_time": "09:30"}
    data[field] = XSS
    r = client.post("/plan", data=data)
    assert r.status_code == 400
    assert XSS not in r.text and "&lt;script&gt;" in r.text


@pytest.mark.parametrize("data", [{"from_station": XSS, "to_station": "新宿"},
                                  {"from_station": "新宿", "to_station": XSS}])
def test_route_inputs_are_escaped(client, data):
    r = client.post("/route", data=data)
    assert r.status_code == 400
    assert XSS not in r.text and "&lt;script&gt;" in r.text


def test_data_derived_strings_are_escaped(client, monkeypatch):
    # OSM / Wikipedia text is data, not markup.
    spot = {"name": XSS, "name_ja": XSS, "name_en": XSS, "station": "上野", "area": "上野",
            "tags": ["history"], "cost_jpy": 0, "hours": "0:00-24:00", "stay_min": 30, "tier": 1,
            "lat": 35.714, "lon": 139.774, "desc_zh": XSS, "desc_ja": XSS, "desc_en": XSS}
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [spot])
    r = client.post("/plan", data={"start_station": "上野", "tags": "history", "rain": "sun"})
    assert r.status_code == 200
    assert XSS not in r.text and r.text.count("&lt;script&gt;") >= 2


def test_station_datalist_is_escaped(client, monkeypatch):
    monkeypatch.setitem(web_app._state, "stations", ["上野", "a'><script>x</script>"])
    r = client.get("/")
    assert "<script>x</script>" not in r.text


@pytest.mark.parametrize("start_time", ["9", "25:00", "9:60", "abc"])
def test_bad_start_time_is_a_friendly_400(client, start_time):
    r = client.post("/plan", data={"start_station": "上野", "tags": "art", "rain": "sun",
                                   "start_time": start_time})
    assert r.status_code == 400 and "<html" in r.text


def test_empty_start_time_falls_back_to_the_default(client):
    # FastAPI treats an empty form field as missing -> Form default 09:30.
    r = client.post("/plan", data={"start_station": "上野", "tags": "art", "rain": "sun",
                                   "start_time": ""})
    assert r.status_code == 200 and "09:30" in r.text


def test_unknown_station_is_a_friendly_400(client):
    r = client.post("/plan", data={"start_station": "XYZ", "tags": "art", "rain": "sun"})
    assert r.status_code == 400 and "XYZ" in r.text


def test_numbers_are_validated_and_clamped(client):
    r = client.post("/plan", data={"start_station": "上野", "tags": "art", "rain": "sun",
                                   "people": "abc"})
    assert r.status_code == 400
    r = client.post("/plan", data={"start_station": "上野", "tags": "art", "rain": "sun",
                                   "people": "1000", "max_spots": "60", "budget": "-1"})
    assert r.status_code == 200 and "· 9 " in r.text


def test_same_station_route_and_security_headers(client):
    r = client.post("/route", data={"from_station": "新宿", "to_station": "新宿"})
    assert r.status_code == 200
    assert "script-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_wikipedia_descriptions_are_attributed(client, monkeypatch):
    spot = {"name": "某神社", "name_ja": "某神社", "name_en": "Some Shrine", "station": "上野",
            "area": "上野", "tags": ["history"], "cost_jpy": 0, "hours": "0:00-24:00", "stay_min": 30,
            "tier": 1, "lat": 35.714, "lon": 139.774, "desc_zh": "", "desc_ja": "説明文", "desc_en": "",
            "desc_source": "Wikipedia",
            "desc_url": "https://ja.wikipedia.org/wiki/%E6%9F%90"}
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [spot])
    r = client.post("/plan?lang=ja", data={"start_station": "上野", "tags": "history", "rain": "sun"})
    assert "https://ja.wikipedia.org/wiki/%E6%9F%90" in r.text and "CC BY-SA 4.0" in r.text
    assert "OpenStreetMap" in r.text and "国土数値情報" in r.text


def test_unpriced_spot_is_shown_as_unverified_not_free(client, monkeypatch):
    # Regression: cost_jpy None (OSM spot) rendered as the "Free" badge.
    spot = {"name": "某神社", "name_ja": "某神社", "name_en": "Some Shrine", "station": "上野",
            "area": "上野", "tags": ["shrine"], "cost_jpy": None, "hours": None, "stay_min": 30,
            "tier": 2, "kind": "shrine", "plannable": True, "lat": 35.714, "lon": 139.774}
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [spot])
    r = client.post("/plan?lang=en", data={"start_station": "上野", "tags": "shrine", "rain": "sun"})
    assert r.status_code == 200
    assert "Price and hours unverified" in r.text and ">Free<" not in r.text


def test_budget_drops_are_listed_with_localised_names(client):
    # Regression: the page read out["dropped_for_time"] (gone) and called
    # budget drops "does not fit the schedule".
    r = client.post("/plan?lang=en", data={"start_station": "上野", "tags": ["art", "history"], "rain": "sun",
                                           "budget": "1200", "people": "1"})
    assert r.status_code == 200
    assert "Dropped to meet the budget" in r.text and "Tokyo National Museum" in r.text


def test_web_app_runs_without_mcp_subprocesses():
    # The web app calls the planner, router and catalogue in-process; MCP is
    # the chat agent's boundary. Importing it must not pull in the MCP client.
    code = ("import sys; import travel_agent.web.app; "
            "print('langchain_mcp_adapters' in sys.modules, 'agent' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["False", "False"]


def test_unknown_tag_is_a_friendly_400(client):
    r = client.post("/plan", data={"start_station": "上野", "tags": ["art", "x" * 50], "rain": "sun"})
    assert r.status_code == 400 and "<html" in r.text


def test_oversized_body_is_refused(client):
    r = client.post("/plan?lang=en", data={"start_station": "上野", "tags": ["art"] * 2000, "rain": "sun"})
    assert r.status_code == 413 and "too large" in r.text


def test_oversized_chunked_body_is_refused(client):
    def chunks():
        for _ in range(100):
            yield b"tags=%E8%89%BA%E6%9C%AF&" * 10
    r = client.post("/plan", content=chunks(), headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413


def test_posts_are_rate_limited_per_client(client, monkeypatch):
    monkeypatch.setattr(web_app, "_limiter", web_app._RateLimiter(3, 60, 100))
    codes = [client.post("/route", data={"from_station": "新宿", "to_station": "東京"}).status_code
             for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_rate_limiter_window_and_key_table_are_bounded():
    now = [0.0]
    lim = web_app._RateLimiter(2, 60, 2, clock=lambda: now[0])
    assert lim.allow("a") and lim.allow("a") and not lim.allow("a")
    now[0] = 61
    assert lim.allow("a")
    lim.allow("b"), lim.allow("c")
    assert len(lim._hits) == 2


def test_client_ip_uses_the_proxy_appended_address_only_when_trusted(monkeypatch):
    from starlette.requests import Request
    scope = {"type": "http", "headers": [(b"x-forwarded-for", b"6.6.6.6, 1.2.3.4")], "client": ("10.0.0.1", 1)}
    monkeypatch.delenv("TRUST_PROXY", raising=False)
    assert web_app._client_ip(Request(scope)) == "10.0.0.1"
    monkeypatch.setenv("TRUST_PROXY", "1")
    assert web_app._client_ip(Request(scope)) == "1.2.3.4"


def test_weather_is_cached_and_bounded_in_time():
    calls = []
    now = [0.0]

    def fetch(city, days, timeout):
        calls.append(city)
        return {"forecast": [{"date": "2026-12-15", "precip_prob_max_pct": 10}]}

    w = live_server.CachedWeather(ttl=3600, fetch=fetch, clock=lambda: now[0])
    asyncio.run(w.ainvoke({"city": "Tokyo", "days": 1}))
    asyncio.run(w.ainvoke({"city": "Tokyo", "days": 1}))
    assert len(calls) == 1
    now[0] = 3601
    asyncio.run(w.ainvoke({"city": "Tokyo", "days": 1}))
    assert len(calls) == 2


def test_weather_timeout_is_cached_as_a_failure():
    import time as _time
    calls = []

    def hang(city, days, timeout):
        calls.append(timeout)
        _time.sleep(1)
        return {}

    w = live_server.CachedWeather(timeout=0.05, fetch=hang)
    for _ in range(2):
        with pytest.raises(TimeoutError):
            asyncio.run(w.ainvoke({"city": "Tokyo", "days": 1}))
    assert calls == [0.025]  # each HTTP call gets half the budget; one attempt


@pytest.mark.parametrize("path,data", [("/plan", {"tags": "art"}), ("/route", {"from_station": "新宿"})])
def test_missing_form_field_is_a_localised_400_page(client, path, data):
    # Regression: FastAPI answered a missing field with a JSON 422.
    r = client.post(path + "?lang=en", data=data)
    assert r.status_code == 400 and "<html" in r.text and "Please check your input" in r.text


def test_price_note_is_shown_in_the_page_language(client):
    r = client.post("/plan?lang=en", data={"start_station": "赤羽橋", "tags": "viewpoint", "rain": "sun",
                                           "max_spots": "1", "budget": "100000", "people": "1"})
    assert r.status_code == 200 and "Main Deck only" in r.text and "メインデッキ" not in r.text


def test_error_pages_carry_the_security_headers(client, monkeypatch):
    # Regression: the 500 page is rendered by Starlette's ServerErrorMiddleware,
    # outside the header middleware, so it went out without CSP / nosniff.

    async def boom(*a, **k):
        raise RuntimeError("internal detail")
    monkeypatch.setattr(web_app, "build_timed_plan", boom)
    r = client.post("/plan", data={"start_station": "上野", "tags": "art", "rain": "sun"})
    assert r.status_code == 500 and "internal detail" not in r.text
    assert "script-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    big = client.post("/plan", data={"start_station": "上野", "tags": ["art"] * 2000})
    assert big.status_code == 413 and big.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("lang,label", [("ja", "屋内"), ("zh", "室内"), ("en", "Indoor")])
def test_form_sends_tag_ids_and_shows_localised_labels(client, lang, label):
    r = client.get(f"/?lang={lang}")
    assert 'value="indoor"' in r.text and f">{label}</span>" in r.text


def test_pages_have_a_title(client):
    assert "<title>東京デイトリップ</title>" in client.get("/?lang=ja").text
    r = client.post("/route?lang=en", data={"from_station": "上野", "to_station": "品川"})
    assert "<title>上野 → 品川 · Tokyo Day Trip</title>" in r.text


def test_route_page_shows_the_fare(client):
    r = client.post("/route?lang=ja", data={"from_station": "四谷三丁目", "to_station": "東池袋"})
    assert "運賃 ¥209" in r.text


def test_route_page_shows_official_km_and_flags_estimates(client):
    r = client.post("/route?lang=ja", data={"from_station": "大宮", "to_station": "東京"})
    assert "営業キロ 30.3 km" in r.text and "一部推定" not in r.text
    r = client.post("/route?lang=ja", data={"from_station": "新宿", "to_station": "横浜"})
    assert "JR湘南新宿ライン" in r.text and "営業キロ 8.6 km" in r.text and "（一部推定）" in r.text


def test_plan_shows_the_bus_to_a_sight_far_from_its_station(client, monkeypatch):
    jindaiji = next(s for s in catalogue.all_spots() if s["name_ja"] == "深大寺")
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [jindaiji])
    r = client.post("/plan?lang=ja", data={"start_station": "調布", "tags": "temple", "rain": "sun"})
    assert "バス（深大寺・運賃別）" in r.text and "· 徒歩" not in r.text
    r = client.post("/plan?lang=ja", data={"start_station": "新宿", "tags": "temple", "rain": "sun"})
    assert " + バス（深大寺・運賃別）" in r.text


@pytest.mark.parametrize("lang,want", [("ja", "予算 ¥500 を超える"), ("zh", "超出预算 ¥500"),
                                       ("en", "Over the ¥500 budget")])
def test_an_empty_plan_page_says_why(client, monkeypatch, lang, want):
    sky = next(s for s in catalogue.all_spots() if s["name_ja"] == "東京スカイツリー")
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [sky])
    r = client.post(f"/plan?lang={lang}", data={"start_station": "押上", "tags": "viewpoint", "rain": "sun",
                                               "budget": "500"})
    assert r.status_code == 200 and want in r.text


def test_plan_shows_weather_mode_lines_and_fares(client):
    # Forecast 20 % (fixture): normal plan, and each rail move shows its lines and fare.
    r = client.post("/plan?lang=en", data={"start_station": "新宿", "tags": ["nature"], "rain": "auto",
                                           "max_spots": "4", "budget": "5000", "people": "2"})
    assert "Forecast: 20% chance of rain → normal plan" in r.text
    assert re.search(r"· [^<·]+線[^<·]* · [^<·]*[\d.]+ km \([^)]+\) · Fare ¥\d+/person", r.text)
    assert re.search(r"Fares ¥\d+", r.text)
    r = client.post("/plan?lang=ja", data={"start_station": "上野", "tags": "art", "rain": "rain"})
    assert "雨を想定（指定）" in r.text


def test_every_page_credits_open_meteo_and_odpt(client):
    # Open-Meteo's CC BY 4.0 terms ask for a link wherever its data is shown.
    for page in (client.get("/?lang=ja").text, client.get("/?lang=en").text):
        assert "https://open-meteo.com/" in page and "CC BY 4.0" in page
        assert "東京都交通局" in page


def test_english_only_wikipedia_text_is_shown_not_just_its_link(client, monkeypatch):
    # Regression: 70 spots have an English Wikipedia summary only; the ja
    # and zh pages showed nothing for them (while the data carried the URL).
    spot = {"name": "某寺", "name_ja": "某寺", "name_en": "Some Temple", "station": "上野",
            "area": "上野", "tags": ["history"], "cost_jpy": 0, "hours": "0:00-24:00", "stay_min": 30,
            "tier": 1, "lat": 35.714, "lon": 139.774, "desc_zh": "", "desc_ja": "",
            "desc_en": "A temple of the Nichiren school.", "desc_source": "Wikipedia",
            "desc_url": "https://en.wikipedia.org/wiki/Some_Temple"}
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [spot])
    for lang in ("ja", "zh"):
        r = client.post(f"/plan?lang={lang}", data={"start_station": "上野", "tags": "history", "rain": "sun"})
        assert 'lang="en">A temple of the Nichiren school.' in r.text
        assert "https://en.wikipedia.org/wiki/Some_Temple" in r.text


def test_first_hop_shows_its_lines_and_fare(client):
    # Regression: the template skipped the move line for the first stop
    # (loop.first), so the ride from the start station had no line or fare.
    r = client.post("/plan?lang=en", data={"start_station": "八王子", "tags": "hiking", "rain": "sun",
                                           "max_spots": "1", "budget": "0", "people": "1"})
    moves = re.findall(r"Travel (\d+) min\s*· ([^<]*)", r.text)
    assert len(moves) == 1, moves
    assert re.fullmatch(r"JR中央線 → 京王電鉄高尾線 · [^·]*km \([^)]+\) · Fare ¥\d+/person\s*", moves[0][1]), moves


def test_unpriced_admissions_are_shown_next_to_the_total(client, monkeypatch):
    nact = next(s for s in catalogue.all_spots() if s["name_ja"] == "国立新美術館")
    monkeypatch.setattr(catalogue, "candidates", lambda tags, start, tier2_cap=40: [nact])
    r = client.post("/plan?lang=ja", data={"start_station": "乃木坂", "tags": "art", "rain": "sun",
                                           "budget": "3000", "people": "1"})
    assert "料金は展覧会ごと" in r.text and "+ 料金未定 1 件" in r.text
