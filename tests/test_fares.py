"""Fare anchors: post-2026-03-14 JR East fares reported in the press
when the revision took effect (Sankei / Yahoo expert coverage)."""
from pathlib import Path

import pytest

from travel_agent.fares import band_fare, route_fare
from travel_agent.rail_router import get_router


def test_band_lookup_and_unpriced_operator():
    assert band_fare("東日本旅客鉄道", 2.0) == 155  # 初乗り IC
    assert band_fare("埼玉高速鉄道", 5.0) is None  # no verified table yet


def test_anchor_fares():
    r = get_router()
    for a, b, expected in [("東京", "新宿", 253), ("立川", "東京", 715),
                           ("立川", "新宿", 528), ("東京", "横浜", 528)]:
        out = r.route(a, b)
        assert out["fare"]["fare_ic_jpy"] == expected, (a, b, out["fare"], out["distance_km"])
        assert out["fare"]["complete"] is True


def test_unpriced_leg_is_reported_not_guessed():
    r = get_router()
    out = r.route("立川北", "多摩センター")  # Tama Monorail — no verified table yet
    assert out["fare"]["fare_ic_jpy"] is None
    assert out["fare"]["unpriced_legs"]


def test_metro_and_toei_anchors():
    r = get_router()
    # 銀座線 full line: official 14.3 km -> Metro band 12-19 -> IC 252.
    # The router's fastest 浅草 -> 渋谷 is 都営浅草線 + 銀座線, so price the
    # Ginza-only ride directly from the line's own edges (this used to be
    # an `if` that silently skipped the assertion).
    import heapq
    import json
    net = json.loads((Path(__file__).resolve().parent.parent / "data" / "rail_network_full.json")
                     .read_text(encoding="utf-8"))
    adj = {}
    for a, b, _m, km in net["東京メトロ銀座線"]["edges"]:
        adj.setdefault(a, []).append((b, km))
        adj.setdefault(b, []).append((a, km))
    dist, pq = {"浅草": 0.0}, [(0.0, "浅草")]
    while pq:
        d, u = heapq.heappop(pq)
        for v, km in adj[u]:
            if d + km < dist.get(v, 1e9):
                dist[v] = d + km
                heapq.heappush(pq, (d + km, v))
    legs = [{"line": "東京メトロ銀座線", "operator": "東京地下鉄", "km": dist["渋谷"],
             "from": "浅草", "to": "渋谷"}]
    assert route_fare(legs)["fare_ic_jpy"] == 252, dist["渋谷"]
    # 都営浅草線 浅草->押上: official 2.6 km -> Toei band 1-4 -> IC 178
    out = r.route("浅草", "押上")
    assert out["fare"]["fare_ic_jpy"] == 178, out["fare"]


def test_metro_toei_transfer_discount():
    legs = [
        {"line": "東京メトロ銀座線", "operator": "東京地下鉄", "km": 4.0},
        {"line": "都営浅草線", "operator": "東京都", "km": 3.0},
    ]
    f = route_fare(legs)
    assert f["transfer_discount_jpy"] == 70
    assert f["fare_ic_jpy"] == 178 + 178 - 70


def test_toei_non_subway_lines_unpriced():
    assert band_fare("東京都", 3.0, "都電荒川線") is None
    assert band_fare("東京都", 3.0, "都営浅草線") == 178


def test_keio_and_seibu_anchors():
    r = get_router()
    for a, b, expected in [("新宿", "調布", 273), ("新宿", "京王八王子", 409),
                           ("渋谷", "吉祥寺", 230), ("西武新宿", "拝島", 521)]:
        out = r.route(a, b)
        assert out["fare"]["fare_ic_jpy"] == expected, (a, b, out["fare"], out["distance_km"])


def test_tokyu_anchors_and_flat_lines():
    r = get_router()
    for a, b, expected in [("代官山", "横浜", 309), ("渋谷", "自由が丘", 180)]:
        out = r.route(a, b)
        assert out["fare"]["fare_ic_jpy"] == expected, (a, b, out["fare"], out["distance_km"])
    assert band_fare("東急電鉄", 3.0, "東急電鉄世田谷線") == 160


def test_odakyu_anchors():
    r = get_router()
    # Official cumulative km: Machida 30.8, Sagami-Ono 32.3 (band 30-33 -> 387);
    # Odakyu-Sagamihara->Shinjuku 34.7 (band 34-37 -> 429, NAVITIME-verified)
    for a, b, expected in [("新宿", "町田", 387), ("新宿", "相模大野", 387),
                           ("小田急相模原", "新宿", 429), ("小田急相模原", "代々木上原", 387)]:
        out = r.route(a, b)
        assert out["fare"]["fare_ic_jpy"] == expected, (a, b, out["fare"], out["distance_km"])


def test_keikyu_and_sotetsu_anchors():
    r = get_router()
    # 品川->京急蒲田 official 8.0 km -> band 7-10 -> 228 (press-verified)
    out = r.route("品川", "京急蒲田")
    assert out["fare"]["fare_ic_jpy"] == 228, out["fare"]
    # 品川->羽田空港: band 277 + airport surcharge 50 = 327 (Asahi-verified)
    out = r.route("品川", "羽田空港第1・第2ターミナル")
    assert out["fare"]["fare_ic_jpy"] == 327, out["fare"]
    # Keikyu special pair fare beats the band table (band would be 347)
    legs = [{"line": "京浜急行電鉄本線", "operator": "京浜急行電鉄",
             "km": 20.0, "from": "品川", "to": "横浜"}]
    assert route_fare(legs)["fare_ic_jpy"] == 313
    # Sotetsu: Yokohama-Ebina 24.6 km -> 324; Yokohama-Futamatagawa 10.4 -> 209
    for a, b, expected in [("横浜", "海老名", 324), ("横浜", "二俣川", 209)]:
        out = r.route(a, b)
        assert out["fare"]["fare_ic_jpy"] == expected, (a, b, out["fare"], out["distance_km"])


def test_tobu_and_keisei_anchors():
    r = get_router()
    for a, b, expected in [("北千住", "西新井", 178), ("池袋", "成増", 261),
                           ("西新井", "草加", 178), ("京成上野", "京成西船", 387),
                           ("日暮里", "京成高砂", 272)]:
        out = r.route(a, b)
        assert out["fare"]["fare_ic_jpy"] == expected, (a, b, out["fare"], out["distance_km"])
    # Keisei Narita Airport line: separate table, deliberately unpriced
    assert band_fare("京成電鉄", 10.0, "京成電鉄成田空港線") is None


def test_small_operator_anchors():
    r = get_router()
    for a, b, expected in [("新橋", "台場", 325), ("新木場", "大崎", 398),
                           ("浜松町", "羽田空港第2ターミナル", 519),
                           ("浜松町", "流通センター", 388)]:
        out = r.route(a, b)
        assert out["fare"]["fare_ic_jpy"] == expected, (a, b, out["fare"], out["distance_km"])


def test_tsukuba_express_anchor():
    # 秋葉原–北千住 7.5 km; the router itself prefers the ¥209 日比谷線.
    assert band_fare("首都圏新都市鉄道", 7.5, official_km=7.5) == 320


def test_yokohama_subway_anchor():
    # Centre-Kita - Shin-Yokohama official 7.4 km -> band 7-11 -> 272.
    # (The Blue Line used to be missing from the network entirely: its
    # N02 name collided with the Green Line's.)
    assert band_fare("横浜市", 5.9) == 272
    out = get_router().route("センター北", "新横浜")
    assert [leg["line"] for leg in out["legs"]] == ["横浜市営地下鉄ブルーライン"]
    assert out["fare"]["fare_ic_jpy"] == 272, out["fare"]


# ---------- per-line fare rules inside merged same-operator units ----------

def _leg(line, operator, km, a="A", b="B"):
    return {"line": line, "operator": operator, "km": km, "from": a, "to": b}


def test_flat_line_is_priced_on_its_own_not_as_the_whole_unit():
    # 世田谷線 (flat 160) + 田園都市線 used to be priced as one flat 160.
    legs = [_leg("東急電鉄世田谷線", "東急電鉄", 1.0, "松陰神社前", "三軒茶屋"),
            _leg("東急電鉄田園都市線", "東急電鉄", 2.9, "三軒茶屋", "渋谷")]
    f = route_fare(legs)
    assert f["fare_ic_jpy"] == 160 + band_fare("東急電鉄", 2.9) and f["complete"]
    out = get_router().route("松陰神社前", "渋谷")
    assert out["fare"]["fare_ic_jpy"] > 160, out["fare"]


def test_line_outside_the_table_is_unpriced_in_either_order():
    main = _leg("京成電鉄本線", "京成電鉄", 10.0)
    narita = _leg("京成電鉄成田空港線", "京成電鉄", 7.0)
    for legs in ([main, narita], [narita, main]):
        f = route_fare(legs)
        assert f["complete"] is False, legs
        assert f["unpriced_legs"] == ["京成電鉄成田空港線"]
        assert f["fare_ic_jpy"] == band_fare("京成電鉄", 10.0, "京成電鉄本線")


def test_toei_tram_is_not_band_priced_with_the_subway():
    f = route_fare([_leg("都営新宿線", "東京都", 3.0), _leg("都営荒川線", "東京都", 10.0)])
    assert f["unpriced_legs"] == ["都営荒川線"] and f["complete"] is False
    assert f["fare_ic_jpy"] == band_fare("東京都", 3.0, "都営新宿線")


def test_metro_toei_discount_needs_a_direct_transfer():
    metro = _leg("東京メトロ南北線", "東京地下鉄", 2.0)
    toei = _leg("都営三田線", "東京都", 1.0)
    jr = _leg("JR山手線", "東日本旅客鉄道", 0.8)
    walk = {"line": "徒歩連絡", "operator": "徒歩", "km": 0.2}
    assert route_fare([toei, jr, metro])["transfer_discount_jpy"] == 0
    assert route_fare([toei, metro])["transfer_discount_jpy"] == 70
    assert route_fare([toei, walk, metro])["transfer_discount_jpy"] == 70
    # Real route: 三田線 -> JR -> 南北線 used to get the discount.
    out = get_router().route("西巣鴨", "王子")
    ops = [leg["operator"] for leg in out["legs"]]
    if "東日本旅客鉄道" in ops:
        assert out["fare"]["transfer_discount_jpy"] == 0, out["legs"]


def test_walk_only_and_empty_journeys_cost_zero():
    assert route_fare([])["fare_ic_jpy"] == 0
    walk = {"line": "徒歩連絡", "operator": "徒歩", "km": 0.6}
    f = route_fare([walk])
    assert f["fare_ic_jpy"] == 0 and f["complete"] is True



def test_official_km_is_not_scaled_by_the_geometry_calibration():
    # Regression: official 営業キロ (東京-神田-御茶ノ水-四ツ谷-新宿) used to be
    # multiplied by the JR calibration factor again, pushing journeys a
    # band too high (東京→三鷹 528, 東京→中野 341, 東京→大宮 528).
    # Expected values: JR East IC fares after the 2026-03-14 revision, as
    # returned by Yahoo!乗換案内 (eval/reference/journeys.json).
    r = get_router()
    for a, b, expected in [("東京", "三鷹", 440), ("東京", "中野", 253), ("東京", "大宮", 616)]:
        out = r.route(a, b)
        assert out["fare"]["fare_ic_jpy"] == expected, (a, b, out["legs"])


def test_band_fare_only_calibrates_the_geometry_part():
    # 24.1 km of official distance stays 24.1 (band <=25 -> 440); the same
    # distance as geometry km is scaled x1.13 to 27.2 (band <=30 -> 528).
    assert band_fare("東日本旅客鉄道", 24.1, official_km=24.1) == 440
    assert band_fare("東日本旅客鉄道", 24.1) == 528


def test_keisei_matsudo_line_uses_its_own_table():
    # The former Shin-Keisei line became the Keisei Matsudo line (2025-04)
    # but keeps its own fare table: 松戸→常盤平 5.6 km -> IC 188.
    assert get_router().route("松戸", "常盤平")["fare"]["fare_ic_jpy"] == 188



def _pair_leg(op, line, a, b, km):
    return {"operator": op, "line": line, "from": a, "to": b, "km": km, "km_official": km}


def test_jr_specific_section_fares_apply_to_the_exact_pair_only():
    # 特定区間運賃 kept by the 2026-03-14 revision (see fare_tables _meta).
    # Regression: 新宿–高尾 was priced on the 41-45 km band (803).
    assert route_fare([_pair_leg("東日本旅客鉄道", "JR中央線", "新宿", "高尾", 42.8)])["fare_ic_jpy"] == 715
    jr_via_shinjuku = [_pair_leg("東日本旅客鉄道", "JR山手線", "渋谷", "新宿", 3.4),
                       _pair_leg("東日本旅客鉄道", "JR中央線", "新宿", "吉祥寺", 12.8)]
    assert route_fare(jr_via_shinjuku)["fare_ic_jpy"] == 281
    # One station further is an ordinary band fare.
    assert route_fare([_pair_leg("東日本旅客鉄道", "JR中央線", "新宿", "西八王子", 39.8)])["fare_ic_jpy"] == 715


def test_tokyo_metro_charges_the_shortest_distance():
    # Tokyo Metro: 「実際にご乗車になる経路に関わらず、発駅から着駅までの最短の
    # キロ程により計算」. Regression: a 19.2 km ride whose stations are
    # 18.2 km apart on the shortest Metro path was charged 293, not 252.
    legs = [_pair_leg("東京地下鉄", "東京メトロ千代田線", "A", "B", 19.2)]
    assert route_fare(legs)["fare_ic_jpy"] == 293
    assert route_fare(legs, shortest_km=lambda op, a, b: (18.2, 18.2))["fare_ic_jpy"] == 252
    # A longer "shortest" path never raises the fare; operators that charge
    # the distance ridden (Keio) ignore it.
    assert route_fare(legs, shortest_km=lambda op, a, b: (30.0, 30.0))["fare_ic_jpy"] == 293
    keio = [_pair_leg("京王電鉄", "京王電鉄京王線", "新宿", "調布", 15.5)]
    assert route_fare(keio, shortest_km=lambda op, a, b: (1.0, 1.0)) == route_fare(keio)


def test_router_measures_the_shortest_metro_distance():
    r = get_router()
    ride = r.route("代々木公園", "北千住")
    short = r.shortest_km("東京地下鉄", "代々木公園", "北千住")
    assert short is not None and short[0] <= sum(leg["km"] for leg in ride["legs"])
    assert r.shortest_km("東京地下鉄", "代々木公園", "立川") is None  # not on Metro


def _walk(a, b):
    return {"operator": "徒歩", "line": "徒歩連絡", "from": a, "to": b, "km": 0.3, "km_official": 0.0}


def test_metro_through_walk_keeps_one_fare():
    # Regression: Metro legs either side of a walking transfer were two
    # fares. 赤坂見附–永田町 is a transfer inside the gates; 日比谷–有楽町 is
    # on the guide's out-of-gate list. 有楽町–銀座 is on neither.
    metro = "東京地下鉄"
    for walk in (("赤坂見附", "永田町"), ("日比谷", "有楽町")):
        legs = [_pair_leg(metro, "東京メトロ丸ノ内線", "四谷三丁目", walk[0], 3.0), _walk(*walk),
                _pair_leg(metro, "東京メトロ有楽町線", walk[1], "東池袋", 4.0)]
        assert route_fare(legs)["fare_ic_jpy"] == 209  # one unit of 7 km
    legs = [_pair_leg(metro, "東京メトロ丸ノ内線", "四谷三丁目", "銀座", 3.0), _walk("銀座", "有楽町"),
            _pair_leg(metro, "東京メトロ有楽町線", "有楽町", "東池袋", 4.0)]
    assert route_fare(legs)["fare_ic_jpy"] == 178 + 178


@pytest.mark.parametrize("a,b,fare", [
    ("四谷三丁目", "東池袋", 209),  # Metro via 赤坂見附/永田町: one fare, shortest distance
    ("吉祥寺", "分倍河原", 341),    # JR 大都市近郊区間: charged on the shortest route
    ("東中野", "蒲田", 440),
    ("牛込柳町", "浜町", 220),      # Toei: the station pair's published fare (ODPT)
])
def test_shortest_route_charging(a, b, fare):
    # Regression: these were 387, 440, 528 and 272.
    assert get_router().route(a, b)["fare"]["fare_ic_jpy"] == fare
