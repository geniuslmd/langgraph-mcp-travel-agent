"""Build the Tokyo rail network from MLIT KSJ N02 open data (nationwide).

Source: 国土数値情報 鉄道データ N02-22 (2022), https://nlftp.mlit.go.jp/ksj/
Method (documented, reproducible):
- Stations/sections clipped to a greater-Tokyo bounding box (BBOX:
  lon 138.85-139.98, lat 35.45-35.95); lines leaving the box are cut at
  its edge (e.g. the Keisei Narita line, Yokohama south of 横浜).
- Each line's adjacent station pairs are recovered from section geometry
  (sections connect adjacent stations); branched lines keep every branch.
- Hop minutes: timetable-checked values win where audited (AUDITED: every
  hop of 山手線/銀座線/丸ノ内線/半蔵門線/都営浅草線 and part of 日比谷線;
  PAIR_OVERRIDES: sections of 中央線/総武線/東海道線/東北線/ゆりかもめ).
  Everything else is dwell + km * 60/cruise with per-category constants
  (CATEGORY_PARAMS) chosen against the audited hops; the free least-squares
  fit is printed for reference only (see the comment there for why).
- Known data quirk: KSJ records physical lines, so JR 山手線 only covers
  the 品川-新宿-田端 arc (the eastern arc is filed under 東北線/東海道線).
  The full Yamanote loop is restored from the audited override.
- Station identity is the station name, except that same-name stations
  more than SAME_NAME_SPLIT_KM apart (single-linkage over every line's
  point) become separate nodes: 赤坂 (Chiyoda line) vs 赤坂 (Fujikyu,
  Yamanashi), but also 浅草 (Tsukuba Express) vs 浅草 (Ginza/Asakusa/Tobu,
  ~600 m away). The router links such pairs by a walking edge when they
  are close enough to walk (see rail_router.SAME_NAME_WALK_KM).
- data/station_coords.json is written here too: the mean of the station's
  in-box N02 points, after the split above.

Rebuild (the source is not vendored; it is ~17 MB zipped):
    curl -LO https://nlftp.mlit.go.jp/ksj/gml/data/N02/N02-22/N02-22_GML.zip
    unzip N02-22_GML.zip 'UTF-8/*' -d n02-22
    python tools/build_network.py --src n02-22/UTF-8

Output is deterministic (edges and stations are sorted), so a rebuild from
the same source produces a byte-identical file.

Source: 「国土数値情報（鉄道データ）」（国土交通省）を加工して作成.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from collections import defaultdict
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
OUT = DATA_DIR / "rail_network_full.json"
COORDS_OUT = DATA_DIR / "station_coords.json"
# Same-name stations whose N02 points are farther apart than this (with no
# chain of closer points between them) are different stations.
SAME_NAME_SPLIT_KM = 0.4
# Tie-break for which same-name cluster keeps the bare name: the one
# nearer central Tokyo (Tokyo station).
CITY_CENTRE = (139.7671, 35.6812)

BBOX = (138.85, 35.45, 139.98, 35.95)
KEEP_RAIL_TYPES = {"11", "12", "14", "15", "16", "21", "23", "24"}

OPERATOR_SHORT = {
    "東日本旅客鉄道": "JR",
    "東京地下鉄": "東京メトロ",
    "東京都交通局": "都営",
    "東京都": "都営",
    "東京臨海高速鉄道": "りんかい線",
    "首都圏新都市鉄道": "つくばエクスプレス",
    "ゆりかもめ": "ゆりかもめ",
    "東京モノレール": "東京モノレール",
    "多摩都市モノレール": "多摩モノレール",
}

# Hand-audited lines (timetable-checked 2026-12): display name ->
# (station order, hop minutes). These override the computed values.
AUDITED = {
    "JR山手線": (
        ["東京", "有楽町", "新橋", "浜松町", "田町", "高輪ゲートウェイ", "品川", "大崎", "五反田", "目黒",
         "恵比寿", "渋谷", "原宿", "代々木", "新宿", "新大久保", "高田馬場", "目白", "池袋", "大塚",
         "巣鴨", "駒込", "田端", "西日暮里", "日暮里", "鶯谷", "上野", "御徒町", "秋葉原", "神田"],
        [2] * 29 + [2],  # last value closes the loop (handled by LOOP_LINES in the router)
    ),
    "東京メトロ銀座線": (
        ["渋谷", "表参道", "外苑前", "青山一丁目", "赤坂見附", "溜池山王", "虎ノ門", "新橋", "銀座", "京橋",
         "日本橋", "三越前", "神田", "末広町", "上野広小路", "上野", "稲荷町", "田原町", "浅草"],
        [2, 2, 2, 2, 2, 2, 2, 2, 1, 2, 1, 1, 2, 2, 1, 2, 2, 3],
    ),
    "東京メトロ丸ノ内線": (
        ["池袋", "新大塚", "茗荷谷", "後楽園", "本郷三丁目", "御茶ノ水", "淡路町", "大手町", "東京", "銀座",
         "霞ケ関", "国会議事堂前", "赤坂見附", "四ツ谷", "四谷三丁目", "新宿御苑前", "新宿三丁目", "新宿"],
        [2, 2, 3, 1, 2, 1, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2],
    ),
    "東京メトロ半蔵門線": (
        ["渋谷", "表参道", "青山一丁目", "永田町", "半蔵門", "九段下", "神保町", "大手町", "三越前", "水天宮前",
         "清澄白河", "住吉", "錦糸町", "押上"],
        [2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 2, 3, 2],
    ),
    "東京メトロ日比谷線": (
        ["上野", "仲御徒町", "秋葉原", "小伝馬町", "人形町", "茅場町", "八丁堀", "築地", "東銀座", "銀座"],
        [1, 2, 1, 2, 1, 1, 2, 1, 1],
    ),
    "都営浅草線": (
        ["押上", "本所吾妻橋", "浅草", "蔵前", "浅草橋", "東日本橋", "人形町", "日本橋", "宝町", "東銀座",
         "新橋", "大門", "三田", "泉岳寺", "高輪台", "五反田"],
        [1, 2, 2, 1, 1, 2, 1, 1, 1, 2, 2, 2, 2, 2, 3],
    ),
}

# Audited hop overrides applied by station pair on other lines:
# (line display name, from, to) -> minutes
PAIR_OVERRIDES = {
    ("JR中央線", "東京", "神田"): 2, ("JR中央線", "神田", "御茶ノ水"): 3,
    ("JR中央線", "御茶ノ水", "四ツ谷"): 4, ("JR中央線", "四ツ谷", "新宿"): 5,
    ("JR総武線", "錦糸町", "両国"): 3, ("JR総武線", "両国", "浅草橋"): 2,
    ("JR総武線", "浅草橋", "秋葉原"): 2, ("JR総武線", "秋葉原", "御茶ノ水"): 2,
    ("JR総武線", "御茶ノ水", "水道橋"): 2, ("JR総武線", "水道橋", "飯田橋"): 2,
    ("JR総武線", "飯田橋", "市ケ谷"): 2, ("JR総武線", "市ケ谷", "四ツ谷"): 2,
    ("JR総武線", "四ツ谷", "信濃町"): 2, ("JR総武線", "信濃町", "千駄ケ谷"): 2,
    ("JR総武線", "千駄ケ谷", "代々木"): 2, ("JR総武線", "代々木", "新宿"): 1,
    ("JR総武線", "新宿", "大久保"): 2,
    ("JR東海道線", "品川", "新橋"): 3, ("JR東海道線", "新橋", "有楽町"): 2,
    ("JR東海道線", "有楽町", "東京"): 2,
    ("JR東北線", "田端", "上中里"): 2, ("JR東北線", "上中里", "王子"): 2,
    ("JR東北線", "王子", "東十条"): 2, ("JR東北線", "東十条", "赤羽"): 3,
    ("ゆりかもめ", "新橋", "汐留"): 1, ("ゆりかもめ", "汐留", "台場海浜公園"): 6,
    ("ゆりかもめ", "台場海浜公園", "市場前"): 9, ("ゆりかもめ", "市場前", "新豊洲"): 2,
}
YURIKAMOME_NAME = "東京臨海新交通臨海線"
# N02 records physical track, including freight-only chords; the JR
# Tokaido-line entry links stations along them as if passenger trains
# stopped there. Drop those, and add the passenger links N02 lacks.
DROP_EDGES = {
    ("JR東海道線", "大井町", "西大井"),      # freight chord, no passenger trains
    ("JR東海道線", "川崎", "新川崎"),        # freight chord (Shinkansen/freight corridor)
    ("JR東海道線", "新川崎", "羽沢横浜国大"),  # Sotetsu-JR trains do not stop at 新川崎
    ("JR東海道線", "羽沢横浜国大", "鶴見"),    # ... nor at 鶴見
    ("JR東海道線", "新川崎", "鶴見"),        # Yokosuka-line trains pass 鶴見 without stopping
    ("JR東海道線", "武蔵小杉", "鶴見"),
    ("東武鉄道伊勢崎線", "押上", "とうきょうスカイツリー"),  # no track: 押上 connects to 曳舟 only
    # The Sobu rapid tunnel (馬喰町) runs straight to 錦糸町; N02 geometry
    # snapped it to the local-line stations it passes under.
    ("JR総武線", "両国", "馬喰町"),
    ("JR総武線", "浅草橋", "馬喰町"),
}
# (line, a, b, minutes): passenger links N02 lacks. Shonan-Shinjuku /
# Sotetsu-JR trains run 大崎 -> 西大井 on a link N02 files under no
# passenger line; Yokosuka-line trains run 新川崎 -> 横浜 non-stop.
EXTRA_EDGES = [
    ("JR東海道線", "大崎", "西大井", 4),
    ("JR東海道線", "新川崎", "横浜", 9),
    # Tokaido-line (rapid track) trains stop only at 新橋/品川/川崎 between
    # 東京 and 横浜; N02 has only the all-stop Keihin-Tohoku sequence.
    ("JR東海道線", "品川", "川崎", 9),
    ("JR東海道線", "川崎", "横浜", 8),
    ("JR総武線", "馬喰町", "錦糸町", 3),
]
# Lines in N02-22 that carry no passengers today; routing over them would
# send people to a closed line.
EXCLUDED_LINES = {
    "都営上野懸垂線": "Ueno Zoo monorail: suspended 2019-11, abolished 2023-12",
}


def haversine_km(a, b):
    (lon1, lat1), (lon2, lat2) = a, b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def polyline_km(coords):
    return sum(haversine_km((c[0], c[1]), (n[0], n[1])) for c, n in zip(coords, coords[1:]))


def centroid(coords):
    return (sum(c[0] for c in coords) / len(coords), sum(c[1] for c in coords) / len(coords))


def in_bbox(pt):
    return BBOX[0] <= pt[0] <= BBOX[2] and BBOX[1] <= pt[1] <= BBOX[3]


def category(operator, rail_type):
    if rail_type in ("14", "15", "23", "24"):
        return "agt"
    if rail_type == "21":
        return "tram"
    if operator in ("東京地下鉄", "東京都交通局", "東京都"):
        return "subway"
    if operator == "東日本旅客鉄道":
        return "jr"
    return "private"


# N02 names some lines only by number. Stripping the number (as done for
# 東京地下鉄 "2号線日比谷線" etc.) would leave Yokohama's 3号線 (Blue Line)
# and 4号線 (Green Line) both as "横浜市", and the later one used to
# overwrite the earlier — silently dropping the whole Blue Line.
NUMBERED_LINE_NAMES = {
    ("横浜市", "1号線"): "横浜市営地下鉄ブルーライン",
    ("横浜市", "3号線"): "横浜市営地下鉄ブルーライン",
    ("横浜市", "4号線"): "横浜市営地下鉄グリーンライン",
}


def display_name(operator, line):
    if (operator, line) in NUMBERED_LINE_NAMES:
        return NUMBERED_LINE_NAMES[(operator, line)]
    line = re.sub(r"^\d+号線", "", line)
    short = OPERATOR_SHORT.get(operator, operator)
    if short in ("ゆりかもめ", "りんかい線"):
        return short
    name = f"{short}{line}"
    return name


def fit_ab(samples):
    """Least squares minutes = a + b*km from (km, minutes) samples."""
    n = len(samples)
    sx = sum(s[0] for s in samples)
    sy = sum(s[1] for s in samples)
    sxx = sum(s[0] ** 2 for s in samples)
    sxy = sum(s[0] * s[1] for s in samples)
    b = (n * sxy - sx * sy) / max(n * sxx - sx * sx, 1e-9)
    a = (sy - b * sx) / n
    return a, b


def cluster_points(occ, limit_km):
    """Single-linkage clusters of (disp, operator, rail_type, pt) tuples."""
    clusters = []
    for o in occ:
        hits = [c for c in clusters if any(haversine_km(o[3], x[3]) <= limit_km for x in c)]
        merged = [o]
        for c in hits:
            merged.extend(c)
            clusters.remove(c)
        clusters.append(merged)
    return clusters


def mean_point(pts):
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def cluster_suffix(cluster):
    ops = sorted({o[1] for o in cluster})
    if ops == ["東京都"] and all(o[2] == "21" for o in cluster):
        return "都電"
    return OPERATOR_SHORT.get(ops[0], ops[0])


def drop_islands(network, coords):
    """Remove stations (and emptied lines) outside the largest component."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
    from rail_router import SAME_NAME_WALK_KM, WALK_RADIUS_KM, _SPLIT_NAME

    adj = defaultdict(set)
    for v in network.values():
        for e in v["edges"]:
            adj[e[0]].add(e[1])
            adj[e[1]].add(e[0])
    names = sorted(adj)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            d = haversine_km(coords[a], coords[b])
            m = _SPLIT_NAME.match(a) or _SPLIT_NAME.match(b)
            same_name = m and {m.group(1)} & {a, b}
            if 0 < d <= WALK_RADIUS_KM or (same_name and d <= SAME_NAME_WALK_KM):
                adj[a].add(b)
                adj[b].add(a)
    seen, comps = set(), []
    for s in names:
        if s in seen:
            continue
        comp, stack = {s}, [s]
        while stack:
            for n in adj[stack.pop()]:
                if n not in comp:
                    comp.add(n)
                    stack.append(n)
        seen |= comp
        comps.append(comp)
    comps.sort(key=len, reverse=True)
    dropped = set().union(*comps[1:]) if len(comps) > 1 else set()
    if not dropped:
        return
    print("unreachable fragments dropped:", [sorted(c) for c in comps[1:]])
    for name in list(network):
        v = network[name]
        v["stations"] = [s for s in v["stations"] if s not in dropped]
        v["edges"] = [e for e in v["edges"] if e[0] not in dropped and e[1] not in dropped]
        if not v["edges"]:
            del network[name]


def main(src: Path, out: Path = OUT, coords_out: Path = COORDS_OUT):
    stations_raw = json.loads((src / "N02-22_Station.geojson").read_text(encoding="utf-8"))["features"]
    sections_raw = json.loads((src / "N02-22_RailroadSection.geojson").read_text(encoding="utf-8"))["features"]

    line_stations = defaultdict(dict)
    line_meta = {}
    station_point = {}
    # Every in-box point of every station feature, for clustering and
    # coordinates: sname -> [(display line, operator, rail type, point)]
    name_points = defaultdict(list)
    for f in stations_raw:
        p = f["properties"]
        if str(p.get("N02_001")) not in KEEP_RAIL_TYPES:
            continue
        pt = centroid(f["geometry"]["coordinates"])
        if not in_bbox(pt):
            continue
        key = f"{p['N02_004']}|{p['N02_003']}"
        line_stations[key][p["N02_005"]] = pt
        station_point[p["N02_005"]] = pt
        line_meta[key] = {"operator": p["N02_004"], "line": p["N02_003"], "rail_type": str(p.get("N02_001"))}
        name_points[p["N02_005"]].append(
            (display_name(p["N02_004"], p["N02_003"]), p["N02_004"], str(p.get("N02_001")), pt))

    # Edge extraction by chaining section geometry: sections are split
    # into fragments whose endpoints often sit mid-track, so matching
    # section endpoints to stations directly loses whole segments
    # (measured: 中央線 新宿-中野 vanished). Instead, build a vertex
    # graph per line from the section polylines, attach each station to
    # its nearest vertex, and expand from each station until reaching
    # vertices attached to other stations — those are the adjacent pairs,
    # with the true along-track distance.
    import heapq as _hq

    def _seg_projection(pt, a, b):
        """Nearest point on segment a-b to pt (in lon/lat space, approx)."""
        ax, ay = a
        bx, by = b
        px, py = pt
        dx, dy = bx - ax, by - ay
        if dx == 0 and dy == 0:
            return a, 0.0
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        return (ax + t * dx, ay + t * dy), t

    def line_edge_km(key, sts):
        secs = [
            f["geometry"]["coordinates"]
            for f in sections_raw
            if f"{f['properties']['N02_004']}|{f['properties']['N02_003']}" == key
            and str(f["properties"].get("N02_001")) in KEEP_RAIL_TYPES
        ]
        if not secs:
            return {}
        adj = defaultdict(dict)
        vertices = []

        def link(a, b):
            d = haversine_km(a, b)
            if d == 0:
                return
            if b not in adj[a] or d < adj[a][b]:
                adj[a][b] = d
                adj[b][a] = d

        for coords in secs:
            pts = [(round(c[0], 6), round(c[1], 6)) for c in coords]
            vertices.extend(pts)
            for a, b in zip(pts, pts[1:]):
                link(a, b)
        # Attach stations to their projection point on the nearest track
        # segment (not just vertices: simplified polylines may have no
        # vertex near a station it passes, which silently dropped the
        # station and merged its two hops into one).
        attach = defaultdict(set)
        for name, pt in sts.items():
            cands = []
            for coords in secs:
                for a, b in zip(coords, coords[1:]):
                    proj, _t = _seg_projection(pt, (a[0], a[1]), (b[0], b[1]))
                    d = haversine_km(proj, pt)
                    if d <= 0.5:
                        cands.append((d, proj, (round(a[0], 6), round(a[1], 6)), (round(b[0], 6), round(b[1], 6))))
            if not cands:
                continue
            cands.sort(key=lambda c: c[0])
            best = cands[0][0]
            for d, proj, ra, rb in cands:
                if d > best + 0.15:
                    break
                node = (round(proj[0], 6), round(proj[1], 6))
                attach[name].add(node)
                link(node, ra)
                link(node, rb)
        vertex_station = defaultdict(set)
        for name, vs in attach.items():
            for v in vs:
                vertex_station[v].add(name)
        edges = {}
        for name, starts in attach.items():
            dist = {v: 0.0 for v in starts}
            pq = [(0.0, v) for v in starts]
            _hq.heapify(pq)
            seen = set()
            while pq:
                d, v = _hq.heappop(pq)
                if v in seen:
                    continue
                seen.add(v)
                others = vertex_station.get(v, set()) - {name}
                if others and d > 0:
                    for other in others:
                        key2 = frozenset((name, other))
                        if key2 not in edges or d < edges[key2]:
                            edges[key2] = max(d, 0.1)
                    continue  # do not expand past another station
                if others and d == 0:
                    for other in others:
                        key2 = frozenset((name, other))
                        cd = haversine_km(sts[name], sts[other])
                        if key2 not in edges or cd < edges[key2]:
                            edges[key2] = max(cd, 0.1)
                    continue
                for nb, w in adj[v].items():
                    if d + w < dist.get(nb, float("inf")):
                        dist[nb] = d + w
                        _hq.heappush(pq, (d + w, nb))
        return edges

    line_edges = {}
    for key, sts in line_stations.items():
        line_edges[key] = line_edge_km(key, sts)

    # First pass: collect each line's edges (adjacent station pairs + km).
    # NOTE: edges, not a single ordered path — branched lines （東北線 via
    # 王子 vs 尾久, 小田原線 branches) lose whole branches if flattened
    # to one path, which measurably broke routing. The router's Dijkstra
    # only needs edges; order is derived when grouping legs.
    raw_lines = {}
    for key, sts in line_stations.items():
        edges = line_edges.get(key, {})
        if len(sts) < 2 or not edges:
            continue
        meta = line_meta[key]
        name = display_name(meta["operator"], meta["line"])
        edge_km = {}
        for pair, km in edges.items():
            a, b = tuple(pair)
            edge_km[(a, b)] = km
            edge_km[(b, a)] = km
        if name in raw_lines:
            # Two N02 lines share one display name (e.g. Yokohama 1号線 and
            # 3号線 are both the Blue Line): merge, never overwrite.
            rl = raw_lines[name]
            rl["stations"] = sorted(set(rl["stations"]) | set(sts))
            for k, km in edge_km.items():
                rl["edge_km"][k] = min(km, rl["edge_km"].get(k, km))
            continue
        raw_lines[name] = {
            "stations": sorted(sts),
            "edge_km": edge_km,
            "operator": meta["operator"],
            "category": category(meta["operator"], meta["rail_type"]),
        }

    # Calibration samples from audited lines: (category, km, audited minutes)
    samples = defaultdict(list)
    for name, (sts, mins) in AUDITED.items():
        rl = raw_lines.get(name)
        if not rl:
            continue
        for a, b, m in zip(sts, sts[1:], mins):
            if (a, b) in rl["edge_km"]:
                samples[rl["category"]].append((rl["edge_km"][(a, b)], m))
    for (line_name, a, b), m in PAIR_OVERRIDES.items():
        rl = raw_lines.get(YURIKAMOME_NAME if line_name == "ゆりかもめ" else line_name)
        if not rl:
            continue
        if (a, b) in rl["edge_km"]:
            samples[rl["category"]].append((rl["edge_km"][(a, b)], m))

    fits = {}
    for cat, ss in samples.items():
        if len(ss) >= 5:
            fits[cat] = fit_ab(ss)
    fits.setdefault("private", fits.get("jr", (1.0, 0.9)))
    if "jr" in fits:
        a, b = fits["jr"]
        fits["private"] = (a + 0.1, b * 1.05)
    fits.setdefault("tram", (0.9, 1.6))
    fits.setdefault("agt", (0.8, 1.2))
    print("calibration fits (minutes = a + b*km):", {k: (round(v[0], 2), round(v[1], 2)) for k, v in fits.items()})
    print("calibration sample counts:", {k: len(v) for k, v in samples.items()})

    # Same-name station collisions: station identity is keyed by name,
    # but 赤坂 (Tokyo Metro) and 赤坂 (Fujikyu, Yamanashi) are different
    # places 60 km apart — name-keying chained them into a phantom
    # 千代田線 -> 大月線 transfer. Closer cases matter too: 浅草 on the
    # Tsukuba Express is a separate station ~600 m from the Ginza/Asakusa/
    # Tobu 浅草, and 早稲田 on the Arakawa tram is ~700 m from the Tozai
    # line's. Single-linkage clustering at SAME_NAME_SPLIT_KM keeps real
    # interchange complexes (新宿, 池袋, 大手町: every point is within
    # walking range of another) together. The cluster serving the most
    # lines keeps the bare name (ties: the one nearer central Tokyo); the
    # others get an operator suffix.
    renames = {}  # (display line, old name) -> new name
    coords = {}  # final station name -> (lon, lat)
    for sname, occ in name_points.items():
        clusters = cluster_points(occ, SAME_NAME_SPLIT_KM)
        clusters.sort(key=lambda c: (-len({o[0] for o in c}),
                                     haversine_km(mean_point([o[3] for o in c]), CITY_CENTRE)))
        coords[sname] = mean_point([o[3] for o in clusters[0]])
        used = {sname}
        for cluster in clusters[1:]:
            new = f"{sname}（{cluster_suffix(cluster)}）"
            n = 2
            while new in used:
                new = f"{sname}（{cluster_suffix(cluster)}{n}）"
                n += 1
            used.add(new)
            coords[new] = mean_point([o[3] for o in cluster])
            for disp, _op, _rt, _pt in cluster:
                renames[(disp, sname)] = new
    if renames:
        print("station name collisions disambiguated:", sorted(set(renames.values())))
        for disp, rl in raw_lines.items():
            rl["stations"] = [renames.get((disp, s), s) for s in rl["stations"]]
            rl["edge_km"] = {
                (renames.get((disp, x), x), renames.get((disp, y), y)): km
                for (x, y), km in rl["edge_km"].items()
            }

    # Constrained category model: minutes = dwell + km * (60 / cruise).
    # The slope is fixed from schedule-speed physics per category and
    # only the dwell constant is fitted to the audited hops — a free
    # 2-parameter least-squares fit measurably collapses (JR audited
    # hops form two clusters: dense Yamanote hops and long Chuo hops;
    # the free fit priced cruise speed at 272 km/h).
    CATEGORY_PARAMS = {
        "subway": (0.55, 1.35),
        "jr": (0.85, 1.0),
        "private": (0.8, 1.1),
        "agt": (0.9, 1.7),
        "tram": (0.7, 2.4),
    }
    MONORAIL_PARAMS = (0.5, 0.85)  # Tokyo Monorail: measured ~56 km/h schedule speed

    network = {}
    for name, rl in raw_lines.items():
        if "新幹線" in name:
            continue  # Shinkansen is not part of a local trip planner
        if name in EXCLUDED_LINES:
            continue
        a, s = MONORAIL_PARAMS if rl["operator"] == "東京モノレール" else CATEGORY_PARAMS[rl["category"]]
        edges = []
        seen = set()
        for (x, y), km in rl["edge_km"].items():
            if (y, x) in seen:
                continue
            seen.add((x, y))
            edges.append([x, y, round(a + s * km, 1), round(km, 2)])
        network[name] = {
            "stations": rl["stations"],
            "edges": edges,
            "operator": rl["operator"],
            "category": rl["category"],
            "source": "MLIT N02-22 open data; minutes = dwell + km*60/cruise per category (calibrated on audited lines) unless audited override",
        }

    def set_edge(line: str, x: str, y: str, minutes: float) -> bool:
        rl = network.get(line)
        if not rl:
            return False
        for e in rl["edges"]:
            if {e[0], e[1]} == {x, y}:
                e[2] = minutes
                return True
        # No direct edge (e.g. the rapid alignment shares the local
        # corridor): insert the audited express edge explicitly.
        if x in station_point and y in station_point:
            km = round(haversine_km(station_point[x], station_point[y]), 2)
            rl["edges"].append([x, y, minutes, km])
            return True
        return False

    # Apply audited overrides (station pairs on full lines).
    for name, (sts, mins) in AUDITED.items():
        hit = False
        for x, y, m in zip(sts, sts[1:], mins):
            hit |= set_edge(name, x, y, m)
        if hit:
            network[name]["audited"] = True
    # Yamanote: KSJ only has the western arc; replace with the audited loop.
    sts, mins = AUDITED["JR山手線"]
    loop_edges = []
    ring = list(zip(sts, sts[1:] + [sts[0]], mins))
    for x, y, m in ring:
        km = round(haversine_km(station_point[x], station_point[y]), 2) if x in station_point and y in station_point else 0
        loop_edges.append([x, y, m, km])
    network["JR山手線"] = {
        "stations": sts,
        "edges": loop_edges,
        "operator": "東日本旅客鉄道",
        "category": "jr",
        "audited": True,
        "loop": True,
        "source": "Audited override: KSJ N02 files the eastern arc under 東北線/東海道線; full loop restored from timetable-checked data",
    }
    for line_name, x, y in DROP_EDGES:
        network[line_name]["edges"] = [e for e in network[line_name]["edges"]
                                       if {e[0], e[1]} != {x, y}]
    for line_name, x, y, m in EXTRA_EDGES:
        km = round(haversine_km(station_point[x], station_point[y]), 2)
        network[line_name]["edges"].append([x, y, m, km])
        if x not in network[line_name]["stations"]:
            network[line_name]["stations"].append(x)
    # Pair overrides.
    for (line_name, x, y), m in PAIR_OVERRIDES.items():
        disp = "ゆりかもめ" if line_name == "ゆりかもめ" else line_name
        if set_edge(disp, x, y, m):
            network[disp]["audited"] = True

    # Drop fragments the bounding box cut off from everything else: the
    # Tobu Ogose line lost both junctions (坂戸, 越生) to the box edge and
    # was left as a 5-station island no route could reach. Connectivity
    # uses the router's own rules (rail edges + walking links).
    drop_islands(network, coords)

    # Deterministic output: edge order used to follow set iteration order
    # (string hashing is randomised per process), so rebuilds differed.
    for v in network.values():
        if not v.get("loop"):  # the Yamanote loop keeps its ring order
            v["stations"] = sorted(set(v["stations"]))
        v["edges"] = sorted(([min(e[0], e[1]), max(e[0], e[1])] + e[2:] for e in v["edges"]),
                            key=lambda e: (e[0], e[1]))
    network = dict(sorted(network.items()))
    out.write_text(json.dumps(network, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    total = {s for v in network.values() for s in v["stations"]}
    missing = sorted(s for s in total if s not in coords)
    if missing:
        raise SystemExit(f"no coordinates for: {missing}")
    station_coords = {s: [round(coords[s][0], 5), round(coords[s][1], 5)] for s in sorted(total)}
    coords_out.write_text(json.dumps(station_coords, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"lines: {len(network)}, unique stations: {len(total)}")
    for probe in ["JR山手線", "東京メトロ銀座線", "JR中央線", "JR東北線", "小田急電鉄小田原線"]:
        if probe in network:
            v = network[probe]
            print(f"  {probe}: {len(v['stations'])} stations, {len(v['edges'])} edges")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--src", type=Path, required=True,
                    help="directory holding N02-22_Station.geojson and N02-22_RailroadSection.geojson (UTF-8)")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--coords-out", type=Path, default=COORDS_OUT)
    args = ap.parse_args()
    main(args.src, args.out, args.coords_out)
