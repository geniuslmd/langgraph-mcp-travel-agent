"""Well-known journeys must use the lines a local would take.

Expected lines follow the first (fastest) result of Yahoo!乗換案内 for a
weekday 10:00 departure (eval/reference/journeys.json, searched
2026-12-14), translated to the network's line names: e.g. 京急空港線特急
羽田→浅草 is one train over 京急空港線, 京急本線 and 都営浅草線 (through
service, no transfer); 湘南新宿ライン 新宿→横浜 runs over the 山手線 corridor
and the Tokaido line via 大崎 (no transfer).
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rail_router import THROUGH_SERVICES, WALK_LINK_LINE, _load, get_router  # noqa: E402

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
    ("新宿", "横浜", ["JR山手線", "JR東海道線"], 0),
    ("大宮", "横浜", ["JR東北線", "JR東海道線"], 0),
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
    ("秋葉原", "北千住", ["つくばエクスプレス常磐新線"], 0),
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
    for (a, b, line, *_rest, new_train), nxt in zip(edges, edges[1:]):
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
