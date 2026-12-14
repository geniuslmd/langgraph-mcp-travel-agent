"""Data-level checks on the generated rail network and station coordinates.

These guard the output of tools/build_network.py without needing the MLIT
source files in CI.
"""
import json
import math
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
NETWORK = json.loads((DATA / "rail_network_full.json").read_text(encoding="utf-8"))
COORDS = json.loads((DATA / "station_coords.json").read_text(encoding="utf-8"))
# Same box the builder clips N02 to (lon/lat).
BBOX = (138.85, 35.45, 139.98, 35.95)


def _km(a, b):
    (lon1, lat1), (lon2, lat2) = a, b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin(math.radians(lat2 - lat1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def test_every_station_has_a_coordinate_inside_the_network_box():
    stations = {s for v in NETWORK.values() for s in v["stations"]}
    assert stations == set(COORDS)
    outside = {s: c for s, c in COORDS.items()
               if not (BBOX[0] <= c[0] <= BBOX[2] and BBOX[1] <= c[1] <= BBOX[3])}
    # Regression: coordinates used to be averaged over every same-name
    # station in Japan, putting 大手町 near Mt Fuji and 江北 in Kyushu.
    assert not outside, outside


def test_adjacent_stations_are_geographically_adjacent():
    bad = []
    for line, spec in NETWORK.items():
        for a, b, _mins, km in spec["edges"]:
            d = _km(COORDS[a], COORDS[b])
            if d > km + 1.5:
                bad.append((line, a, b, km, round(d, 1)))
    assert not bad, bad[:10]


def test_tx_asakusa_is_a_separate_station():
    tx = NETWORK["つくばエクスプレス常磐新線"]["stations"]
    assert "浅草（つくばエクスプレス）" in tx and "浅草" not in tx
    assert "浅草" in NETWORK["東京メトロ銀座線"]["stations"]
    assert "浅草" in NETWORK["都営浅草線"]["stations"]
    assert 0.4 < _km(COORDS["浅草"], COORDS["浅草（つくばエクスプレス）"]) < 1.0


def test_arakawa_tram_waseda_is_a_separate_station():
    assert "早稲田（都電）" in NETWORK["都営荒川線"]["stations"]
    assert "早稲田" in NETWORK["東京メトロ東西線"]["stations"]


def test_real_interchanges_stay_merged():
    for station, lines in [("新宿", ["JR山手線", "京王電鉄京王線", "都営大江戸線"]),
                           ("池袋", ["東京メトロ副都心線", "西武鉄道池袋線"]),
                           ("大手町", ["都営三田線", "東京メトロ丸ノ内線"])]:
        for line in lines:
            assert station in NETWORK[line]["stations"], (station, line)


def test_yokohama_blue_line_is_present():
    # The Blue (3号線) and Green (4号線) lines used to collide on the
    # display name "横浜市" and the Green Line overwrote the Blue Line.
    blue = NETWORK["横浜市営地下鉄ブルーライン"]["stations"]
    assert {"中川", "あざみ野", "新横浜", "横浜"} <= set(blue)
    assert "中山" in NETWORK["横浜市営地下鉄グリーンライン"]["stations"]
    assert "横浜市" not in NETWORK


def test_closed_lines_are_not_routable():
    # The Ueno Zoo monorail (都営上野懸垂線) stopped in 2019 and was
    # abolished in 2023; N02-22 still lists it.
    net = NETWORK
    assert "都営上野懸垂線" not in net
    assert not any("上野動物園" in s for v in net.values() for s in v["stations"])


def test_ginza_line_has_no_chord_past_mitsukoshimae():
    # The audited station list used to skip 三越前, inserting a 日本橋–神田
    # chord that bypassed a real stop.
    edges = {frozenset(e[:2]) for e in NETWORK["東京メトロ銀座線"]["edges"]}
    assert frozenset({"日本橋", "神田"}) not in edges
    assert frozenset({"日本橋", "三越前"}) in edges and frozenset({"三越前", "神田"}) in edges
