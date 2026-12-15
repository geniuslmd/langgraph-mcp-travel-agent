"""Spot catalogue consistency with the station coordinates it was built on."""
import json

from tools.build_spots_osm import haversine_m, load_stations, nearest_station
from travel_agent.paths import ROOT

EXT = json.loads((ROOT / "data" / "spots_extended.json").read_text(encoding="utf-8"))
COORDS = json.loads((ROOT / "data" / "station_coords.json").read_text(encoding="utf-8"))


def test_tier2_walk_distance_matches_the_assigned_station():
    bad = []
    for s in EXT:
        lon, lat = COORDS[s["station"]]
        d = haversine_m(s["lat"], s["lon"], lat, lon)
        if abs(d - s["walk_m_from_station"]) > 5 or d > 1500:
            bad.append((s["name_ja"], s["station"], s["walk_m_from_station"], round(d)))
    # Regression: spots had been assigned using station coordinates that
    # were off by up to hundreds of km (e.g. spots near Hanno under 中野).
    assert not bad, (len(bad), bad[:5])


def test_tier2_station_is_the_nearest_one_sampled():
    stations = load_stations()
    for s in EXT[::97]:
        best, _ = nearest_station(s["lat"], s["lon"], stations)
        assert best == s["station"], (s["name_ja"], s["station"], best)


def test_tier1_hours_are_machine_readable():
    # Regression: 明治神宫 "日出-日落" and 代代木公园 "全天" crashed the timed
    # planner (POST /plan from 原宿 with 自然 -> 500).
    import re
    tier1 = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))
    bad = [(s["name"], s["hours"]) for s in tier1
           if not re.fullmatch(r"\d{1,2}:\d{2}-\d{1,2}:\d{2}", s["hours"])]
    assert not bad, bad


def test_wikipedia_descriptions_carry_their_article_url():
    # CC BY-SA attribution needs the article, not just "Wikipedia".
    from urllib.parse import unquote
    wiki = [s for s in EXT if s.get("desc_source") == "Wikipedia"]
    assert wiki
    for s in wiki:
        lang, title = s["wiki"].split(":", 1)
        assert unquote(s["desc_url"]) == f"https://{lang}.wikipedia.org/wiki/{title.strip().replace(' ', '_')}"


def _square(lat, lon, d=0.001):
    return [{"lat": lat - d, "lon": lon - d}, {"lat": lat - d, "lon": lon + d},
            {"lat": lat + d, "lon": lon + d}, {"lat": lat + d, "lon": lon - d},
            {"lat": lat - d, "lon": lon - d}]


def test_curation_drops_venue_interiors_and_marks_only_free_outdoor_spots_plannable():
    from tools.curate_tier2 import curate

    def spot(name, tags, lat, lon):
        return {"name": name, "name_ja": name, "tags": tags, "lat": lat, "lon": lon,
                "cost_jpy": 0, "hours": "0:00-24:00"}

    venues = {"elements": [{"type": "way", "tags": {"tourism": "zoo", "name": "Z"},
                            "geometry": _square(35.0, 139.0)}]}
    big = {"minlat": 35.1, "maxlat": 35.102, "minlon": 139.1, "maxlon": 139.102}
    parks = {"elements": [{"tags": {"name": "大公園"}, "bounds": big},
                          {"tags": {"name": "有料公園", "fee": "yes"}, "bounds": big},
                          {"tags": {"name": "小公園"},
                           "bounds": {"minlat": 35.2, "maxlat": 35.2003, "minlon": 139.2, "maxlon": 139.2003}}]}
    raw = [spot("トラ", ["sightseeing"], 35.0, 139.0),                          # zoo enclosure
           spot("園内稲荷", ["shrine", "history"], 35.0002, 139.0002),         # shrine behind the zoo gate
           spot("大公園", ["park", "nature", "stroll"], 35.101, 139.101),
           spot("有料公園", ["park", "nature", "stroll"], 35.101, 139.101),
           spot("小公園", ["park", "nature", "stroll"], 35.2001, 139.2001),
           spot("某展望台", ["viewpoint", "stroll"], 35.5, 139.5),
           spot("某寺", ["temple", "history"], 35.6, 139.6)]
    out, stats = curate(raw, venues, parks)
    by = {s["name"]: s for s in out}
    assert "トラ" not in by and stats["dropped_inside_venue"] == 1
    assert {n for n, s in by.items() if s["plannable"]} == {"大公園", "某寺"}
    assert all(s["cost_jpy"] is None and s["hours"] is None for s in out)


def test_tier1_corrections_are_applied_and_dated():
    # Regressions: 庭の湯 was listed as free, Tokyo Tower at an old price,
    # 野間記念館 (closed since 2019) as open, and a made-up zh name in 千駄木.
    by = {s["name"]: s for s in json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))}
    assert by["丰岛园庭之汤"]["cost_jpy"] > 0
    assert by["东京塔"]["cost_jpy"] == 1500
    assert "讲谈社野间纪念馆" not in by and "千驮木指观音" not in by
    import re
    for s in by.values():
        if "verified_at" in s:
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", s["verified_at"]) and s["source"]
        if "last_entry" in s:
            assert re.fullmatch(r"\d{1,2}:\d{2}", s["last_entry"])
    from tools.fix_tier1 import apply
    assert apply(list(by.values())) == list(by.values())  # idempotent: nothing left to apply


def test_religious_organisation_halls_and_cemeteries_are_not_plannable():
    from tools.curate_tier2 import NOT_A_SIGHT

    for name in ("創価学会 新宿若松会館", "立正佼成会 港教会", "玉円寺墓地", "金比羅社; 大鳥社; 稲荷社"):
        assert NOT_A_SIGHT.search(name), name
    for name in ("真光寺", "浅草寺", "町田市立真光寺公園", "稲荷神社"):
        assert not NOT_A_SIGHT.search(name), name
    ext = json.loads((ROOT / "data" / "spots_extended.json").read_text(encoding="utf-8"))
    assert not [s["name_ja"] for s in ext if s.get("plannable") and NOT_A_SIGHT.search(s["name_ja"])]


def test_every_tier1_spot_says_whether_it_was_verified():
    spots = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))
    assert {s["verified"] for s in spots} <= {"price+hours", "hours", "price", "no"}
    for s in spots:
        if s["verified"] != "no":
            assert s["verified_at"] and s["source"].startswith("http"), s["name_ja"]
    by_name = {s["name_ja"]: s for s in spots}
    assert by_name["三鷹の森ジブリ美術館"]["reservation_required"] is True
    for name in ("国立新美術館", "東京都美術館"):  # free building, ticketed exhibitions
        assert by_name[name]["cost_jpy"] is None and by_name[name]["price_note"]["en"]
    assert "garden" in by_name["東京都庭園美術館"]["tags"] and by_name["東京都庭園美術館"]["cost_jpy"] is None


def test_a_curated_spot_mapped_again_is_not_planned():
    # Regression: 宮下公園 (OSM) is ミヤシタパーク (tier 1); a plan went
    # ミヤシタパーク -> 宮下公園 (1 min) as two stops.
    from tools.curate_tier2 import duplicate_of

    tier1 = [{"name_ja": "ミヤシタパーク", "tags": ["park", "shopping"], "lat": 35.6618, "lon": 139.7018},
             {"name_ja": "井の頭恩賜公園", "tags": ["nature", "stroll", "park"], "lat": 35.6997, "lon": 139.5730},
             {"name_ja": "浅草寺", "tags": ["temple"], "lat": 35.7148, "lon": 139.7967}]
    assert duplicate_of({"name_ja": "宮下公園", "kind": "park", "lat": 35.6619, "lon": 139.7019}, tier1)
    assert duplicate_of({"name_ja": "井の頭恩賜公園（西園）", "kind": "park", "lat": 35.700, "lon": 139.566}, tier1)
    # Same spot, different kind: 浅草神社 is not 浅草寺.
    assert duplicate_of({"name_ja": "浅草神社", "kind": "shrine", "lat": 35.7150, "lon": 139.7970}, tier1) is None
    ext = {(s["name_ja"], s["station"]): s for s in json.loads((ROOT / "data" / "spots_extended.json")
                                                               .read_text(encoding="utf-8"))}
    assert not ext[("宮下公園", "渋谷")]["plannable"]


def test_places_closed_to_visitors_are_not_planned():
    # Regression: 桜田門 + shrine started at 宮中三殿, inside the Imperial Palace.
    from tools.curate_tier2 import curate

    def spot(name, lat, lon, tags=("shrine", "history")):
        return {"name_ja": name, "tags": list(tags), "lat": lat, "lon": lon, "station": "x"}

    corners = ((35.0, 139.0), (35.0, 139.1), (35.1, 139.1), (35.1, 139.0), (35.0, 139.0))
    square = [{"lat": a, "lon": b} for a, b in corners]
    closed = {"elements": [
        {"type": "way", "tags": {"access": "private", "name": "皇居"}, "geometry": square},
        {"type": "node", "lat": 35.3, "lon": 139.3, "tags": {"access": "private", "name": "社内神社"}}]}
    raw = [spot("宮中三殿", 35.05, 139.05), spot("外の神社", 35.2, 139.05), spot("社内神社", 35.3, 139.3),
           spot("隣の神社", 35.3003, 139.3), spot("公園", 35.05, 139.05, ("park", "nature", "stroll"))]
    raw[-1]["park_m2"] = 50_000  # its centre falls on the neighbour; the park itself is open
    out, stats = curate(raw, None, None, [], closed)
    assert [s["plannable"] for s in out] == [False, True, False, True, True]
    assert out[0]["closed_area"] == "皇居" and stats["closed"] == 2
    again, _ = curate(out, None, None, [], None)  # without the outlines the mark is kept
    assert [s["plannable"] for s in again] == [False, True, False, True, True]


def test_the_catalogue_has_no_closed_place_in_plans():
    closed = {s["name_ja"] for s in EXT if s.get("closed_area")}
    assert "宮中三殿" in closed
    assert not any(s["plannable"] for s in EXT if s.get("closed_area"))
