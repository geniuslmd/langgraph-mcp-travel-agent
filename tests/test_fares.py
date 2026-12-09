"""Fare anchors: post-2026-03-14 JR East fares reported in the press
when the revision took effect (Sankei / Yahoo expert coverage)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fares import band_fare, route_fare  # noqa: E402
from rail_router import get_router  # noqa: E402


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
    # 銀座線 full line: official 14.3 km -> Metro band 12-19 -> IC 252
    out = r.route("浅草", "渋谷")
    metro = [l for l in out["legs"] if l["operator"] == "東京地下鉄"]
    if metro and out["fare"]["fare_ic_jpy"] is not None and len(out["legs"]) == 1:
        assert out["fare"]["fare_ic_jpy"] == 252, out["fare"]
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
    for a, b, expected in [("渋谷", "横浜", 309), ("渋谷", "自由が丘", 180)]:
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
                           ("浜松町", "流通センター", 388), ("秋葉原", "北千住", 320)]:
        out = r.route(a, b)
        assert out["fare"]["fare_ic_jpy"] == expected, (a, b, out["fare"], out["distance_km"])


def test_yokohama_subway_table_level():
    # Table-level check only: the rail network is missing several Blue
    # Line stations (Nakagawa and the whole southern half), so no
    # router anchor is claimed for this operator.
    # Centre-Kita - Shin-Yokohama official 7.4 km -> band <=11 -> 272
    assert band_fare("横浜市", 5.9) == 272
