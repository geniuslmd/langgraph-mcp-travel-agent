"""Record the operator fare rules beyond distance bands in data/fare_tables.json.

Idempotent: sets the rule fields and their sources, and replaces two stale
notes. Rules recorded here:

- Shortest-distance charging (``fare_on_shortest_route``):
  * Tokyo Metro, per its 営業のご案内 (2026-03-14 edition).
  * JR East inside the Tokyo 大都市近郊区間, which covers the whole JR part
    of this network: a journey that starts and ends inside it is charged
    on the cheapest route, whatever route is ridden (旅客営業規則,
    大都市近郊区間内相互発着の場合の特例).
  * Toei subway: Toei publishes one fare per station pair, that of the
    shortest route (ODPT odpt:RailwayFare, provided by 東京都交通局).
- Tokyo Metro transfers through a walk (``through_walks``): stations with
  different names where a Metro-to-Metro transfer keeps one through fare,
  either inside the gates or out of them within 60 minutes (営業のご案内
  2026-03-14, p. 6, 「改札口をいったん出場する東京メトロ線の乗換駅」).

Usage: python -m tools.fare_rules
"""
from __future__ import annotations

import json

from travel_agent.paths import DATA_DIR

PATH = DATA_DIR / "fare_tables.json"

METRO_GUIDE = ("東京メトロ 営業のご案内 (2026-03-14 edition, "
               "https://www.tokyometro.jp/support/guide/operation/pdf/information_20260314.pdf)")

# Different-name station pairs; same-name transfers are one node in the network.
METRO_THROUGH_WALKS = {
    "in_gate": [["赤坂見附", "永田町"], ["溜池山王", "国会議事堂前"]],
    "out_of_gate_60min": [["日比谷", "有楽町"], ["淡路町", "新御茶ノ水"], ["上野広小路", "仲御徒町"],
                          ["人形町", "水天宮前"], ["築地", "新富町"], ["銀座", "銀座一丁目"],
                          ["虎ノ門", "虎ノ門ヒルズ"]],
}


def apply(tables: dict) -> dict:
    meta = tables["_meta"]
    meta["note"] = (
        "Distance-band fare tables (IC fares) transcribed from published tables, with each operator's "
        "source below. Fares are looked up on official 営業キロ per edge where data/edge_km_official.json "
        "has it and on calibrated MLIT N02 geometry kilometres elsewhere, so a leg on a fallback edge near "
        "a band boundary can land one band off. Operators without a verified table return no fare rather "
        "than a guess."
    )
    meta["tokyu"].pop("odakyu_note", None)  # superseded by odakyu.correction
    meta["tokyo_metro"]["source"] = (
        f"{METRO_GUIDE}, p. 1: IC bands 1-6 km 178, 7-11 209, 12-19 252, 20-27 293, 28-40 324 "
        "(barrier-free fee included)."
    )
    meta["tokyo_metro"]["through_walks"] = (
        "Metro-to-Metro transfers between differently named stations that keep one through fare: "
        "in_gate pairs are connected inside the gates; out_of_gate_60min pairs are the guide's list of "
        f"「改札口をいったん出場する東京メトロ線の乗換駅」 (re-entry within 60 minutes). Source: {METRO_GUIDE}, p. 6."
    )
    meta["jr_east"]["shortest_route"] = (
        "Inside the Tokyo 大都市近郊区間 (all JR lines of this network) a journey is charged on the cheapest "
        "route between its two stations, whatever route is ridden (JR East 旅客営業規則, "
        "大都市近郊区間内相互発着の場合の特例). With one fare table that is the shortest 営業キロ."
    )
    meta["toei_subway"]["shortest_route"] = (
        "Toei publishes one fare per station pair, the shortest route's, whatever route is ridden "
        "(ODPT odpt:RailwayFare, operator-provided; e.g. 牛込柳町-浜町 220 although the 大江戸線 the long way "
        "round is 272 by distance)."
    )
    tables["東日本旅客鉄道"]["fare_on_shortest_route"] = True
    tables["東京都"]["fare_on_shortest_route"] = True
    tables["東京地下鉄"]["through_walks"] = METRO_THROUGH_WALKS
    return tables


def main() -> int:
    tables = apply(json.loads(PATH.read_text(encoding="utf-8")))
    PATH.write_text(json.dumps(tables, ensure_ascii=False, indent=1), encoding="utf-8")
    print("fare rules recorded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
