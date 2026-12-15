"""Split JR services that MLIT N02 files under one line name.

N02 files railways by official line name, so trains that a rider sees as
different services share one line in data/rail_network_full.json, and the
router took a change between them for "the same train":

- "JR東海道線" holds both the 京浜東北・東海道 track (東京–品川–川崎–横浜) and the
  品鶴線 track that 横須賀線 and 湘南新宿ライン trains use (品川/大崎–西大井–
  武蔵小杉–新川崎–横浜). A 京浜東北 ride from 王子 "continued" onto the 品鶴線 at
  品川. The 品鶴線 edges, and the 相鉄直通 link 武蔵小杉–羽沢横浜国大, move to
  "JR横須賀線", which also gets its own 東京–新橋–品川 run (separate platforms;
  東京–新橋 is derived from 東京–有楽町–新橋, minutes and km summed).
- "JR中央線" holds both the rapid (新宿–四ツ谷–御茶ノ水) and the local track
  (新宿–代々木–…–水道橋–御茶ノ水), and the router let a rapid train's
  express saving apply on the local track. The local-only edges move to
  "JR中央・総武線各駅停車" (all-stop), which also runs 中野–新宿 beside the
  rapid. Its hop minutes are the timetable values listed for the 総武線
  local in tools/build_network.py PAIR_OVERRIDES: they were meant for this
  track but were filed with "ケ" spellings the network does not use (市ケ谷,
  千駄ケ谷), so only fragments landed on "JR総武線"; those are removed.

- "JR東北線" links 尾久 to 王子, 西日暮里 and 上中里: N02 snapped the
  宇都宮線/高崎線 track, which passes those stations without stopping, to
  them. No train runs 王子–尾久–西日暮里, yet 大宮→東京 was routed that way
  (29.87 km, two geometry edges). Those edges go; the rapid track becomes
  "JR宇都宮・高崎線" (上野東京ライン): 大宮–さいたま新都心–浦和–赤羽–尾久–上野–東京, its
  stops, running on into the 東海道線 at 東京 and the 高崎線/宇都宮線 at
  大宮. Its kilometres are straight-line between the stations (official
  営業キロ come from tools/build_official_km.py, run after this) and its
  minutes use the network's JR model (build_network.CATEGORY_PARAMS).

- What is left of "JR東北線" still mixed 京浜東北線 and 埼京線, joined by a
  snapped 北赤羽–川口 edge: 浦和→大崎 "stayed on the train" through it
  (浦和→赤羽 13.33 km, official 11.0). "JR東海道線" mixed the 京浜東北線 local
  stops with the 東海道線's own (東京–新橋–品川–川崎–横浜), and the 埼京線 and
  湘南新宿ライン appeared as "JR赤羽線" + "JR山手線". These become, stop by
  stop, the trains a rider sees:
  "JR京浜東北線" 大宮–東京–横浜; "JR東海道線" its own five stops;
  "JR埼京線" 大宮–武蔵浦和–赤羽–池袋–新宿–渋谷–恵比寿–大崎 (replacing JR赤羽線);
  "JR湘南新宿ライン" 大宮–浦和–赤羽–池袋–…–大崎, on to JR横須賀線 (it passes
  さいたま新都心, where its track has no platform); "JR宇都宮線" 大宮–土呂–東大宮;
  and "JR常磐線" gets its own 日暮里–上野–東京–新橋–品川. Edges that skip a stop
  every train makes (与野–大宮, 大宮–東大宮, 浜松町–高輪ゲートウェイ) go.
  Stops: ja.wikipedia.org articles of each line, checked 2026-12-15.

Each line also gets ``timetable_edges``: the hops whose minutes are
timetable values (PAIR_OVERRIDES) or already a rapid's (the hops added
here), on which the router applies no express saving.

Official 営業キロ move with their edges. Order: tools/build_network.py,
this, tools/build_official_km.py, tools/toei_run_times.py. Idempotent.

Usage: python -m tools.split_jr_services
"""
from __future__ import annotations

import json
import math

from tools.build_network import CATEGORY_PARAMS, PAIR_OVERRIDES
from travel_agent.paths import DATA_DIR

NETWORK = DATA_DIR / "rail_network_full.json"
OFFICIAL = DATA_DIR / "edge_km_official.json"

TOKAIDO, YOKOSUKA = "JR東海道線", "JR横須賀線"
YOKOSUKA_MOVE = {frozenset(p) for p in (("品川", "西大井"), ("大崎", "西大井"), ("西大井", "武蔵小杉"),
                                        ("武蔵小杉", "新川崎"), ("新川崎", "横浜"), ("武蔵小杉", "羽沢横浜国大"))}
YOKOSUKA_COPY = {frozenset(("新橋", "品川"))}
YOKOSUKA_DERIVED = ("東京", "有楽町", "新橋")

CHUO, SOBU, LOCAL = "JR中央線", "JR総武線", "JR中央・総武線各駅停車"
LOCAL_PATH = ("中野", "東中野", "大久保", "新宿", "代々木", "千駄ヶ谷", "信濃町", "四ツ谷", "市ヶ谷",
              "飯田橋", "水道橋", "御茶ノ水")
LOCAL_SHARED = 3  # 中野–東中野–大久保–新宿: the rapid runs here too (kept on JR中央線)


TOHOKU, RAPID = "JR東北線", "JR宇都宮・高崎線"
SNAPPED = {frozenset(p) for p in (("王子", "尾久"), ("尾久", "西日暮里"), ("上中里", "尾久"))}
RAPID_STOPS = ("大宮", "さいたま新都心", "浦和", "赤羽", "尾久", "上野", "東京")


KEIHIN, SAIKYO, SHONAN = "JR京浜東北線", "JR埼京線", "JR湘南新宿ライン"
UTSUNOMIYA, JOBAN, AKABANE, YAMANOTE = "JR宇都宮線", "JR常磐線", "JR赤羽線", "JR山手線"
KEIHIN_STOPS = ("大宮", "さいたま新都心", "与野", "北浦和", "浦和", "南浦和", "蕨", "西川口", "川口", "赤羽",
                "東十条", "王子", "上中里", "田端", "西日暮里", "日暮里", "鶯谷", "上野", "御徒町", "秋葉原",
                "神田", "東京", "有楽町", "新橋", "浜松町", "田町", "高輪ゲートウェイ", "品川", "大井町", "大森",
                "蒲田", "川崎", "鶴見", "新子安", "東神奈川", "横浜")
SAIKYO_STOPS = ("大宮", "北与野", "与野本町", "南与野", "中浦和", "武蔵浦和", "北戸田", "戸田", "戸田公園",
                "浮間舟渡", "北赤羽", "赤羽", "十条", "板橋", "池袋")
FREIGHT_STOPS = ("池袋", "新宿", "渋谷", "恵比寿", "大崎")  # 山手貨物線: 埼京線 and 湘南新宿ライン
SHONAN_STOPS = ("大宮", "浦和", "赤羽", *FREIGHT_STOPS)
TOKAIDO_STOPS = ("東京", "新橋", "品川", "川崎", "横浜")
UTSUNOMIYA_STOPS = ("大宮", "土呂", "東大宮")
JOBAN_ADDED = ("日暮里", "上野", "東京", "新橋", "品川")  # 上野東京ライン; about half of the trains go past 上野
# 湘南新宿ライン runs 赤羽–池袋 past 田端 (11.3 km of track), not on the 赤羽線.
VIA = {frozenset(("赤羽", "池袋")): "田端"}


def _key(a: str, b: str, table: dict) -> str | None:
    return next((k for k in (f"{a}|{b}", f"{b}|{a}") if k in table), None)


def _norm(name: str) -> str:
    return name.replace("ケ", "ヶ")


def _timetable_minutes(line: str) -> dict[frozenset, float]:
    return {frozenset((_norm(x), _norm(y))): m for (ln, x, y), m in PAIR_OVERRIDES.items() if ln == line}


def _new_line(template: dict, edges: list, note: str) -> dict:
    return {**{k: v for k, v in template.items() if k not in ("stations", "edges", "timetable_edges")},
            "stations": sorted({s for e in edges for s in e[:2]}), "edges": edges,
            "source": template["source"] + "; " + note}


def _split_yokosuka(network: dict, official: dict) -> None:
    src = network[TOKAIDO]
    keep, moved = [], []
    for edge in src["edges"]:
        pair = frozenset(edge[:2])
        (moved if pair in YOKOSUKA_MOVE else keep).append(edge)
        if pair in YOKOSUKA_COPY:
            moved.append(list(edge))
    by_pair = {frozenset(e[:2]): e for e in src["edges"]}
    path = YOKOSUKA_DERIVED
    hops = [by_pair[frozenset(p)] for p in zip(path, path[1:])]
    moved.append([path[0], path[-1], round(sum(h[2] for h in hops), 2), round(sum(h[3] for h in hops), 2)])
    src_km, dst_km = official.get(TOKAIDO, {}), {}
    for e in moved:
        k = _key(e[0], e[1], src_km)
        if k is not None:
            dst_km[k] = src_km[k] if frozenset(e[:2]) in YOKOSUKA_COPY else src_km.pop(k)
    hop_keys = [_key(x, y, src_km) for x, y in zip(path, path[1:])]
    if all(hop_keys):
        dst_km[f"{path[0]}|{path[-1]}"] = round(sum(src_km[k] for k in hop_keys), 1)
    src["edges"] = keep
    src["stations"] = sorted({s for e in keep for s in e[:2]})
    network[YOKOSUKA] = _new_line(src, moved, "品鶴線 split from JR東海道線 by tools/split_jr_services.py")
    official[YOKOSUKA] = dst_km


def _split_chuo_sobu_local(network: dict, official: dict) -> None:
    chuo, sobu = network[CHUO], network[SOBU]
    minutes = _timetable_minutes(SOBU)
    hops = [frozenset(p) for p in zip(LOCAL_PATH, LOCAL_PATH[1:])]
    shared = set(hops[:LOCAL_SHARED])
    local_only = set(hops) - shared
    chuo_by_pair = {frozenset(e[:2]): e for e in chuo["edges"]}
    edges, km = [], {}
    for pair in hops:
        e = chuo_by_pair[pair]
        edges.append([e[0], e[1], minutes.get(pair, e[2]), e[3]])
        k = _key(e[0], e[1], official[CHUO])
        if k is not None:
            km[k] = official[CHUO][k] if pair in shared else official[CHUO].pop(k)
    chuo["edges"] = [e for e in chuo["edges"] if frozenset(e[:2]) not in local_only]
    chuo["stations"] = sorted({s for e in chuo["edges"] for s in e[:2]})
    stray = [e for e in sobu["edges"] if frozenset(e[:2]) in set(hops)]
    sobu["edges"] = [e for e in sobu["edges"] if e not in stray]
    sobu["stations"] = sorted({s for e in sobu["edges"] for s in e[:2]})
    for e in stray:
        k = _key(e[0], e[1], official[SOBU])
        if k is not None:
            official[SOBU].pop(k)
    network[LOCAL] = _new_line(chuo, edges, "Chuo-Sobu local track split from JR中央線 by tools/split_jr_services.py")
    official[LOCAL] = km


def _haversine_km(p1: list[float], p2: list[float]) -> float:
    (lon1, lat1), (lon2, lat2) = p1, p2
    q1, q2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin(math.radians(lat2 - lat1) / 2) ** 2
         + math.cos(q1) * math.cos(q2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def _add_utsunomiya_rapid(network: dict, official: dict, coords: dict) -> None:
    tohoku = network[TOHOKU]
    tohoku["edges"] = [e for e in tohoku["edges"] if frozenset(e[:2]) not in SNAPPED]
    tohoku["stations"] = sorted({s for e in tohoku["edges"] for s in e[:2]})
    for pair in SNAPPED:
        k = _key(*sorted(pair), official.get(TOHOKU, {}))
        if k is not None:
            official[TOHOKU].pop(k)
    dwell, per_km = CATEGORY_PARAMS["jr"]
    edges = []
    for a, b in zip(RAPID_STOPS, RAPID_STOPS[1:]):
        km = round(_haversine_km(coords[a], coords[b]), 2)
        edges.append([a, b, round(dwell + per_km * km, 1), km])
    network[RAPID] = _new_line(tohoku, edges, "上野東京ライン rapid stops added by tools/split_jr_services.py "
                                              "(straight-line km, JR minutes model)")


def _split_by_service(network: dict, official: dict, coords: dict) -> None:
    """京浜東北線, 埼京線, 湘南新宿ライン, 宇都宮線, 東海道線 and 常磐線 as ridden."""
    old = (TOHOKU, AKABANE, TOKAIDO)
    pool = {}
    for line in (*old, YOKOSUKA, RAPID):
        for e in network[line]["edges"]:
            pool.setdefault(frozenset(e[:2]), e)
    km = {}
    for line in (*old, YOKOSUKA, RAPID, JOBAN, YAMANOTE):
        for k, v in official.get(line, {}).items():
            km.setdefault(frozenset(k.split("|")), v)
    km |= {frozenset(("日暮里", "上野")): km[frozenset(("日暮里", "鶯谷"))] + km[frozenset(("鶯谷", "上野"))]}
    dwell, per_km = CATEGORY_PARAMS["jr"]

    def hops(stops: tuple, known: bool = True) -> list:
        edges = []
        for a, b in zip(stops, stops[1:]):
            e = pool.get(frozenset((a, b))) if known else None
            if e is None:
                path = [a, *([VIA[frozenset((a, b))]] if frozenset((a, b)) in VIA else []), b]
                geo = round(sum(_haversine_km(coords[x], coords[y]) for x, y in zip(path, path[1:])), 2)
                e = [a, b, round(dwell + per_km * km.get(frozenset((a, b)), geo), 1), geo]
            edges.append([a, b, e[2], e[3]])
        return edges

    template, note = network[TOHOKU], "split by service by tools/split_jr_services.py"
    joban = network[JOBAN]
    lines = {KEIHIN: hops(KEIHIN_STOPS), SAIKYO: hops(SAIKYO_STOPS) + hops(FREIGHT_STOPS),
             SHONAN: hops(SHONAN_STOPS[:2], known=False) + hops(SHONAN_STOPS[1:]),
             UTSUNOMIYA: hops(UTSUNOMIYA_STOPS), TOKAIDO: hops(TOKAIDO_STOPS),
             JOBAN: joban["edges"] + hops(JOBAN_ADDED[:3])}  # the rest: _extend_joban
    for line in (TOHOKU, AKABANE):
        network.pop(line)
        official.pop(line, None)
    for line, edges in lines.items():
        network[line] = _new_line(joban if line == JOBAN else template, edges, note)
        official[line] = {f"{a}|{b}": km[frozenset((a, b))] for a, b, *_ in edges if frozenset((a, b)) in km}


def _extend_joban(network: dict, official: dict) -> None:
    """常磐線 trains run on past 東京 to 品川 (柏→品川 is one seat), on the
    東海道線's tracks: its hops are copied, as in _split_by_service."""
    for a, b in (("東京", "新橋"), ("新橋", "品川")):
        edge = next(e for e in network[TOKAIDO]["edges"] if set(e[:2]) == {a, b})
        network[JOBAN]["edges"].append(list(edge))
        official[JOBAN][f"{a}|{b}"] = official[TOKAIDO][_key(a, b, official[TOKAIDO])]
    network[JOBAN]["stations"] = sorted({s for e in network[JOBAN]["edges"] for s in e[:2]})


def _mark_timetable_edges(network: dict) -> None:
    rapid = {SAIKYO: FREIGHT_STOPS, JOBAN: JOBAN_ADDED}  # hops added as a rapid's
    for line in {ln for ln, _x, _y in PAIR_OVERRIDES} | {LOCAL, YOKOSUKA, KEIHIN, *rapid}:
        if line not in network:
            continue
        timed = _timetable_minutes(SOBU if line == LOCAL else line)
        if line == YOKOSUKA:  # its 品川–新橋–東京 run copies the 東海道線 timetable hops
            timed = {**_timetable_minutes(TOKAIDO), frozenset(("東京", "新橋")): None}
        if line in (TOKAIDO, KEIHIN):  # one override table each in build_network, by the N02 line name
            timed = {**_timetable_minutes(TOKAIDO), **_timetable_minutes(TOHOKU), frozenset(("東京", "新橋")): None}
        if line in rapid:
            timed = dict.fromkeys(frozenset(p) for p in zip(rapid[line], rapid[line][1:]))
        found = sorted("|".join(sorted(e[:2])) for e in network[line]["edges"] if frozenset(e[:2]) in timed)
        if found:
            network[line]["timetable_edges"] = found
        else:
            network[line].pop("timetable_edges", None)


def split(network: dict, official: dict, coords: dict) -> None:
    if YOKOSUKA not in network:
        _split_yokosuka(network, official)
    if LOCAL not in network:
        _split_chuo_sobu_local(network, official)
    if RAPID not in network:
        _add_utsunomiya_rapid(network, official, coords)
    if SAIKYO not in network:
        _split_by_service(network, official, coords)
    if "品川" not in network[JOBAN]["stations"]:
        _extend_joban(network, official)
    _mark_timetable_edges(network)
    meta = official.get("_meta")
    if meta:
        meta["edges_total"] = sum(len(spec["edges"]) for spec in network.values())
        meta["edges_official"] = sum(
            1 for line, spec in network.items() for x, y, *_ in spec["edges"]
            if _key(x, y, official.get(line, {})) is not None)


def main() -> int:
    network = json.loads(NETWORK.read_text(encoding="utf-8"))
    official = json.loads(OFFICIAL.read_text(encoding="utf-8"))
    coords = json.loads((DATA_DIR / "station_coords.json").read_text(encoding="utf-8"))
    split(network, official, coords)
    NETWORK.write_text(json.dumps(dict(sorted(network.items())), ensure_ascii=False, indent=1) + "\n",
                       encoding="utf-8")
    OFFICIAL.write_text(json.dumps(dict(sorted(official.items())), ensure_ascii=False, indent=1) + "\n",
                        encoding="utf-8")
    for line in (YOKOSUKA, LOCAL, RAPID, KEIHIN, SAIKYO, SHONAN, UTSUNOMIYA, TOKAIDO, JOBAN):
        print(f"{line}: {len(network[line]['edges'])} edges, {len(official.get(line, {}))} with official km")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
