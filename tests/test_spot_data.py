"""Spot catalogue consistency with the station coordinates it was built on."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from build_spots_osm import haversine_m, load_stations, nearest_station  # noqa: E402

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
    from curate_tier2 import curate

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
    raw = [spot("トラ", ["观光"], 35.0, 139.0),                          # zoo enclosure
           spot("園内稲荷", ["神社", "历史"], 35.0002, 139.0002),         # shrine behind the zoo gate
           spot("大公園", ["公园", "自然", "散步"], 35.101, 139.101),
           spot("有料公園", ["公园", "自然", "散步"], 35.101, 139.101),
           spot("小公園", ["公园", "自然", "散步"], 35.2001, 139.2001),
           spot("某展望台", ["展望", "散步"], 35.5, 139.5),
           spot("某寺", ["寺庙", "历史"], 35.6, 139.6)]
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
    sys.path.insert(0, str(ROOT / "tools"))
    from fix_tier1 import apply
    assert apply(list(by.values())) == list(by.values())  # idempotent: nothing left to apply
