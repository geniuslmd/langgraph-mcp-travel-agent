"""Well-known journeys must use the lines a local would take.

Expected lines follow the first (fastest) result of Yahoo!乗換案内 for a
weekday 10:00 departure (eval/reference/journeys.json, searched
2026-12-14), translated to the network's line names: e.g. 京急空港線特急
羽田→浅草 is one train over 京急空港線, 京急本線 and 都営浅草線 (through
service, no transfer); 湘南新宿ライン 新宿→横浜 runs on to the 横須賀線
(品鶴線) track at 大崎 (no transfer). The entries marked "stops" were not looked
up there: they follow from each line's stops and through services. Those marked
"cheaper" differ from the fastest result on purpose: the fare counts too.
"""

import pytest

from travel_agent.rail_router import THROUGH_SERVICES, WALK_LINK_LINE, _load, get_router

JOURNEYS = [
    # (from, to, lines in order, transfers)
    ("渋谷", "浅草", ["東京メトロ銀座線"], 0),
    ("羽田空港第1・第2ターミナル", "浅草",
     ["京浜急行電鉄空港線", "京浜急行電鉄本線", "都営浅草線"], 0),
    ("泉岳寺", "横浜", ["京浜急行電鉄本線"], 0),
    ("品川", "羽田空港第1・第2ターミナル", ["京浜急行電鉄本線", "京浜急行電鉄空港線"], 0),
    ("東京", "三鷹", ["JR中央線"], 0),
    ("新宿", "東京", ["JR中央線"], 0),
    ("東京", "横浜", ["JR東海道線"], 0),
    ("新宿", "横浜", ["JR湘南新宿ライン", "JR横須賀線"], 0),
    ("渋谷", "横浜", ["東急電鉄東横線"], 0),  # cheaper: ¥309, not the fastest's ¥440, for 0.2 min more
    ("武蔵浦和", "新宿", ["JR埼京線"], 0),  # stops
    ("浦和", "大崎", ["JR湘南新宿ライン"], 0),  # stops; rode a 北赤羽–川口 edge no train runs on
    ("川越", "武蔵浦和", ["JR川越線", "JR埼京線"], 0),  # stops: 埼京線 trains run through to 川越
    ("新宿", "新木場", ["JR埼京線", "りんかい線"], 0),  # stops
    ("王子", "蒲田", ["JR京浜東北線"], 0),  # stops; was JR東北線 + JR東海道線
    ("大宮", "横浜", ["JR宇都宮・高崎線", "JR東海道線"], 0),  # 上野東京ライン
    ("池袋", "東京", ["東京メトロ丸ノ内線"], 0),
    ("上野", "北千住", ["東京メトロ日比谷線"], 0),
    ("中目黒", "上野", ["東京メトロ日比谷線"], 0),
    ("上野", "押上", ["東京メトロ銀座線", "都営浅草線"], 1),
    ("新宿", "調布", ["京王電鉄京王線"], 0),
    ("渋谷", "吉祥寺", ["京王電鉄井の頭線"], 0),
    ("新宿", "町田", ["小田急電鉄小田原線"], 0),
    ("渋谷", "中央林間", ["東急電鉄田園都市線"], 0),
    ("目黒", "日吉", ["東急電鉄目黒線", "東急電鉄東横線"], 0),
    ("池袋", "所沢", ["西武鉄道池袋線"], 0),
    ("池袋", "川越", ["東武鉄道東上本線"], 0),
    ("大崎", "新木場", ["りんかい線"], 0),
    ("秋葉原", "北千住", ["東京メトロ日比谷線"], 0),  # cheaper: ¥209, not the fastest's ¥320
    ("柏", "品川", ["JR常磐線"], 0),  # stops: 上野東京ライン
    ("上野", "品川", ["JR宇都宮・高崎線", "JR東海道線"], 0),  # stops; the same tracks, the more frequent trains
    ("新宿", "西武新宿", [WALK_LINK_LINE], 0),  # ~600 m: walk, don't ride
]


@pytest.mark.parametrize("a,b,lines,transfers", JOURNEYS, ids=[f"{a}-{b}" for a, b, *_ in JOURNEYS])
def test_standard_journey_lines(a, b, lines, transfers):
    out = get_router().route(a, b)
    got = [leg["line"] for leg in out["legs"]]
    assert got == lines, (got, out["total_minutes_approx"], out["fare"]["fare_ic_jpy"])
    assert out["transfers"] == transfers


def test_through_services_exist_in_the_network():
    net = _load("rail_network_full.json")

    def edge(line, x, y):
        return any({e[0], e[1]} == {x, y} for e in net[line]["edges"])

    for st, la, fa, lb, tb in THROUGH_SERVICES:
        assert edge(la, fa, st) and edge(lb, st, tb), (st, la, fa, lb, tb)


def test_through_service_direction_is_respected():
    # Hibiya-line trains continue NORTH from 北千住 on the Tobu line; riding
    # them south towards 押上 is a change of train, so 上野→押上 must not be
    # offered as a seat-stay via 北千住.
    out = get_router().route("上野", "押上")
    assert "東武鉄道伊勢崎線" not in [leg["line"] for leg in out["legs"]]


def test_branch_reversal_is_a_change_of_train():
    # 押上 (Hanzomon through track) joins the Tobu line at 曳舟 facing north;
    # going on to とうきょうスカイツリー/浅草 means changing trains there.
    r = get_router()
    edges = r._search("錦糸町", "浅草", 10.0)
    for (_a, b, line, *_rest), nxt in zip(edges, edges[1:]):
        if b == "曳舟" and line == nxt[2] == "東武鉄道伊勢崎線" and nxt[1] == "とうきょうスカイツリー":
            assert nxt[-1] is True


def test_walks_are_single_links():
    r = get_router()
    for a, b in [("浜松町", "浅草"), ("東京", "上野"), ("新宿", "渋谷")]:
        legs = r.route(a, b)["legs"]
        for x, y in zip(legs, legs[1:]):
            assert not (x["line"] == y["line"] == WALK_LINK_LINE)


def test_station_name_variants_resolve():
    r = get_router()
    assert r.canonical("霞ケ関") == "霞ヶ関"
    assert r.canonical("新宿駅") == "新宿"
    assert r.route("霞ケ関", "銀座")["to"] == "銀座" and "error" not in r.route("霞ケ関", "銀座")


def test_keihin_tohoku_and_yokosuka_are_different_trains():
    # Regression: N02 files both under JR東海道線, so a 京浜東北 ride from 王子
    # "continued" onto the 品鶴線 at 品川 (王子→武蔵小杉 with 0 transfers).
    r = get_router()
    out = r.route("王子", "西大井")
    assert out["transfers"] >= 1, [(leg["line"], leg["from"], leg["to"]) for leg in out["legs"]]
    assert "JR横須賀線" in [leg["line"] for leg in out["legs"]]
    jr = [leg["line"] for leg in r.route("東京", "武蔵小杉")["legs"]]
    assert jr == ["JR横須賀線"]


def test_rapid_saving_does_not_apply_on_the_local_track():
    # Regression: the Chuo local track was on JR中央線 with the rapid, so a
    # 新宿→浅草橋 local "ran" at rapid speed (20 min door to door 新宿→浅草).
    out = get_router().route("新宿", "飯田橋")
    assert [leg["line"] for leg in out["legs"]] == ["JR中央・総武線各駅停車"]
    assert out["ride_minutes"] == 11  # 1 + 5 x 2 timetable minutes, no rapid saving
    assert get_router().route("新宿", "浅草")["total_minutes_approx"] >= 25


@pytest.mark.parametrize("a,b,avoid,want", [
    ("新宿", "羽田空港第3ターミナル", "東京モノレール東京モノレール羽田線", "京浜急行電鉄空港線"),  # ¥580 not ¥869
    ("原宿", "表参道", "東京メトロ半蔵門線", "東京メトロ千代田線"),  # not via 渋谷 (¥333)
])
def test_fares_count_when_choosing_the_route(a, b, avoid, want):
    out = get_router().route(a, b)
    lines = [leg["line"] for leg in out["legs"]]
    assert avoid not in lines and want in lines, (lines, out["fare"]["fare_ic_jpy"])


# One-seat rides across JR line names, from each service's stops (not from
# the router): a change of line data must not lose one. 柏→品川 was lost when
# JR東北線 was split by service.
@pytest.mark.parametrize("a,b", [
    ("柏", "品川"), ("品川", "柏"), ("新橋", "松戸"), ("宮原", "新宿"), ("土呂", "横浜"), ("武蔵小杉", "大宮"),
    ("羽沢横浜国大", "新宿"), ("町田", "桜木町"), ("青梅", "東京"), ("川越", "武蔵浦和"), ("渋谷", "国際展示場"),
    ("大井町", "桜木町"), ("武蔵五日市", "昭島"),
])
def test_jr_through_trains_are_one_seat(a, b):
    out = get_router().route(a, b)
    assert out["transfers"] == 0, [(leg["line"], leg["to"]) for leg in out["legs"]]


def test_joban_trains_do_not_run_past_shinagawa():
    out = get_router().route("柏", "川崎")
    assert out["transfers"] >= 1


def test_candidates_include_routes_on_other_operators():
    # Regression: the searches on time alone agreed on JR for 渋谷→横浜, so
    # the fare never got to decide. A search that avoids the best route's
    # operators, and one with the fare in its cost, must find the others.
    r = get_router()
    on_time = r._search("渋谷", "横浜", 10.0)
    assert {r._line_operator[e[2]] for e in on_time} == {"東日本旅客鉄道"}
    for kw in ({"with_fare": True}, {"avoid": "東日本旅客鉄道"}):
        assert {r._line_operator[e[2]] for e in r._search("渋谷", "横浜", 10.0, **kw)} == {"東急電鉄"}


def test_fare_rates_approximate_the_tables():
    from travel_agent.fares import band_fare, fare_rate

    for op, line in (("東日本旅客鉄道", "JR中央線"),
                     ("東京地下鉄", "東京メトロ銀座線"), ("東急電鉄", "東急電鉄東横線")):
        board, per_km = fare_rate(op, line)
        for km in (5, 15, 25, 35):
            assert abs(board + per_km * km - band_fare(op, km, line, km)) <= 80, (op, km)
    assert fare_rate("東急電鉄", "東急電鉄世田谷線") == (160.0, 0.0)  # flat
    assert fare_rate("北総鉄道", "北総鉄道北総線") == (0.0, 0.0)  # no table: nothing assumed


def test_toei_hops_use_the_timetable():
    net = _load("rail_network_full.json")
    for line in ("都営浅草線", "都営三田線", "都営新宿線", "都営大江戸線"):
        timed = set(net[line]["timetable_edges"])
        assert len(timed) >= len(net[line]["edges"]) - 1, line  # 大江戸線: one loop hop unmatched
    assert "express services are not modelled" not in get_router().route("新宿", "東京")["note"]


def test_no_unofficial_walk_between_two_metro_fares():
    # Regression: 神谷町→麹町 walked 霞ヶ関→桜田門 (not an official Metro
    # transfer) and paid two fares, ¥356; 日比谷→有楽町 is a listed one.
    out = get_router().route("神谷町", "麹町")
    walks = [(leg["from"], leg["to"]) for leg in out["legs"] if leg["line"] == WALK_LINK_LINE]
    assert ("霞ヶ関", "桜田門") not in walks
    assert out["fare"]["fare_ic_jpy"] == 178, out["legs"]


def test_through_train_beats_a_change_that_saves_minutes():
    # Regression: 巣鴨→日吉 changed at 渋谷 instead of staying on the
    # 三田線 -> 目黒線 through train (in THROUGH_SERVICES at 目黒).
    out = get_router().route("巣鴨", "日吉")
    assert [leg["line"] for leg in out["legs"]][:2] == ["都営三田線", "東急電鉄目黒線"]
    assert out["transfers"] == 0


def test_omiya_tokyo_uses_real_track_and_official_km():
    # Regression: N02 snapped the 宇都宮線 track to 王子/西日暮里, and 大宮→東京
    # rode 王子–尾久–西日暮里 (no train does) for 29.87 km, two of them geometry
    # km; the official 営業キロ is 30.3.
    out = get_router().route("大宮", "東京")
    stations = {leg["from"] for leg in out["legs"]} | {leg["to"] for leg in out["legs"]}
    assert "王子" not in stations and "西日暮里" not in stations
    assert all(leg["km"] == leg["km_official"] for leg in out["legs"])
    assert [u["fare_km"] for u in out["fare"]["fare_units"]] == [30.3]  # JR charges the shortest route
    net = _load("rail_network_full.json")
    assert {"JR東北線", "JR赤羽線"}.isdisjoint(net)  # split by service
    pairs = {frozenset(e[:2]) for spec in net.values() for e in spec["edges"]}
    assert not pairs & {frozenset(p) for p in (("王子", "尾久"), ("尾久", "西日暮里"), ("北赤羽", "川口"),
                                               ("与野", "大宮"), ("大宮", "東大宮"))}


@pytest.mark.parametrize("a,b,km,charged", [
    ("大宮", "東京", 30.3, 30.3),  # was 30.5: the 尾久 branch is charged as via 田端
    ("大宮", "尾久", 22.1, 22.1),  # ... but not for a ride that ends at 尾久
    ("浦和", "赤羽", 11.0, 11.0),
    ("浦和", "大崎", 29.9, 29.9),  # 浦和–赤羽 was 13.33; 赤羽–池袋 charged via 十条, not 田端
    ("武蔵浦和", "赤羽", 10.6, 10.6),  # had an estimated 北赤羽–赤羽 hop
    ("大宮", "新宿", 28.3, 27.4),  # ridden on the 埼京線, charged 0.9 km less via 浦和
])
def test_leg_km_is_the_official_distance_of_the_line_ridden(a, b, km, charged):
    out = get_router().route(a, b)
    assert out["distance_km"] == km and not out["distance_estimated"]
    assert not any(leg["km_estimated"] for leg in out["legs"])
    assert [u["fare_km"] for u in out["fare"]["fare_units"]] == [charged]


def test_estimated_km_are_flagged():
    out = get_router().route("新宿", "横浜")  # 大崎–西大井 has no official figure
    assert out["distance_estimated"]
    assert [leg["km_estimated"] for leg in out["legs"]] == [False, True]
