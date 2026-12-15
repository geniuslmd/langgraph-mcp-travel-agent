"""In-process rail router over the MLIT network.

Extracted from local_server so batch callers (the itinerary planner, the
evaluation harness) can price hundreds of routes without an MCP round-trip
per query — through MCP each call costs ~1 s of session overhead, which made
one plan take ~188 s. In-process, a route costs milliseconds after the
one-time graph build, and results are memoised per process.

The MCP tool in local_server delegates here too, so both paths return the
identical payload.
"""
from __future__ import annotations

import functools
import hashlib
import heapq
import json
import math
import re
import sys
import threading
import zlib
from array import array
from collections import OrderedDict

from travel_agent.paths import DATA_DIR

# Reported time allowance per transfer (walk between platforms + wait).
TRANSFER_PENALTY_MIN = 5
# Search costs. A transfer costs more than its reported allowance because
# riders avoid them (a seat, no platform change, no missed connection):
# Japanese journey planners likewise prefer a direct train that is a few
# minutes slower. Walking minutes are weighted up for the same reason.
SEARCH_TRANSFER_COST = (10.0, 4.0, 20.0)  # one search per value -> candidates
# Discomfort per transfer when ranking the candidates: the main search's
# value, so a seat-stay through train (三田線 -> 目黒線 巣鴨→日吉) beats a
# change that saves a few minutes, as in the search itself.
TRANSFER_DISCOMFORT_MIN = SEARCH_TRANSFER_COST[0]
WALK_WEIGHT = 1.5
# Fares count in the ranking of candidate routes: yen per minute of travel
# time (a value-of-time of 2,400 yen/hour). Ranking needs candidates to rank:
# searches on time alone all returned the same route where a cheaper one was
# 0.2 min behind (渋谷→横浜, JR ¥440 and 東横線 ¥309). So
# - one more search adds each operator's fare as a boarding charge plus a
#   rate per km (fares.fare_rate, a line fitted through its table);
# - for each operator on the best route so far, one search makes riding it
#   AVOID_FACTOR times as long, which finds the best route on other lines
#   (at the highest transfer cost: the alternative worth having is simple).
# The exact fares of the routes found then decide, in generalised_cost.
YEN_PER_MINUTE = 40.0
AVOID_FACTOR = 1.5
# Express trains: the hop minutes are all-stop estimates, but on JR and
# private railways most riders of a long ride are on a rapid/express that
# skips about half the stops, each skip saving ~1 min of braking, dwell and
# acceleration. Approximated as 0.5 min off every hop after the first on
# the same train (lines of category "jr" / "private" that have such
# services). Not fitted to any reference data.
EXPRESS_SAVING_MIN = 0.5
EXPRESS_CATEGORIES = ("jr", "private")
# All-stop-only lines within those categories (no rapid/express service).
NO_EXPRESS_LINES = frozenset({
    "JR山手線", "JR鶴見線", "JR相模線", "JR五日市線", "JR八高線",
    "東急電鉄池上線", "東急電鉄東急多摩川線", "東急電鉄こどもの国線",
    "京王電鉄動物園線", "京王電鉄競馬場線", "東武鉄道亀戸線", "東武鉄道大師線",
    "京浜急行電鉄大師線", "西武鉄道多摩川線", "西武鉄道多摩湖線", "西武鉄道豊島線",
    "西武鉄道西武園線", "流鉄流山線", "JR中央・総武線各駅停車",
    "JR京浜東北線",
    # their hops are already the rapid's stops
    "JR宇都宮・高崎線", "JR宇都宮線", "JR湘南新宿ライン", "JR東海道線",
})
# Continuing on the same line (or a through service) at an angle sharper
# than this is a reversal at a branch junction: a change of train.
REVERSAL_COS = -0.5
# 常磐線 trains run past 東京 to 品川 on the 東海道線's tracks, in the same
# minutes. A rider within that stretch is told the 東海道線, the more frequent
# one: a tie-break far below the resolution of the times.
TIE_BREAK_MIN = 0.01
SHARED_TRACK = frozenset({("JR常磐線", frozenset(("東京", "新橋"))), ("JR常磐線", frozenset(("新橋", "品川")))})
WALK_LINK_LINE = "徒歩連絡"
ROUTE_CACHE_SIZE = 20_000
REACH_CACHE_SIZE = 64  # one-to-all tables (~1,000 floats each)
REACH_FILE = "reach_minutes.bin"  # all of them, precomputed by tools/build_reach.py
WALK_RADIUS_KM = 0.45
# Same-name stations that the network builder split apart because they are
# separate stations (浅草 vs 浅草（つくばエクスプレス）, ~600 m) are still
# walkable; link them up to this distance.
SAME_NAME_WALK_KM = 1.0
_SPLIT_NAME = re.compile(r"^(.+)（[^）]+）$")

# Through services: a train arriving at `station` on line A from station
# `from_a` continues onto line B towards `to_b` (and the reverse), so riders
# stay seated: no transfer, no penalty. Neighbours pin the direction --
# 日比谷線 trains continue north from 北千住 on the Tobu line, not south
# towards 浅草. Tests check that every entry exists in the network.
THROUGH_SERVICES: tuple[tuple[str, str, str, str, str], ...] = (
    # (station, line A, from_a, line B, to_b)
    # Subway <-> private / JR through-running
    ("泉岳寺", "都営浅草線", "三田", "京浜急行電鉄本線", "品川"),
    ("押上", "都営浅草線", "本所吾妻橋", "京成電鉄押上線", "京成曳舟"),
    ("押上", "東京メトロ半蔵門線", "錦糸町", "東武鉄道伊勢崎線", "曳舟"),
    ("渋谷", "東京メトロ半蔵門線", "表参道", "東急電鉄田園都市線", "池尻大橋"),
    ("渋谷", "東京メトロ副都心線", "明治神宮前", "東急電鉄東横線", "代官山"),
    ("目黒", "東京メトロ南北線", "白金台", "東急電鉄目黒線", "不動前"),
    ("目黒", "都営三田線", "白金台", "東急電鉄目黒線", "不動前"),
    ("赤羽岩淵", "東京メトロ南北線", "志茂", "埼玉高速鉄道埼玉高速鉄道線", "川口元郷"),
    ("北千住", "東京メトロ日比谷線", "南千住", "東武鉄道伊勢崎線", "小菅"),
    ("綾瀬", "東京メトロ千代田線", "北千住", "JR常磐線", "亀有"),
    ("代々木上原", "東京メトロ千代田線", "代々木公園", "小田急電鉄小田原線", "東北沢"),
    ("中野", "東京メトロ東西線", "落合", "JR中央線", "高円寺"),
    ("和光市", "東京メトロ有楽町線", "地下鉄成増", "東武鉄道東上本線", "朝霞"),
    ("小竹向原", "東京メトロ有楽町線", "千川", "西武鉄道西武有楽町線", "新桜台"),
    ("小竹向原", "東京メトロ副都心線", "千川", "西武鉄道西武有楽町線", "新桜台"),
    # N02 files the shared 小竹向原–和光市 track under the Yurakucho line only
    ("小竹向原", "東京メトロ副都心線", "千川", "東京メトロ有楽町線", "氷川台"),
    ("練馬", "西武鉄道西武有楽町線", "新桜台", "西武鉄道池袋線", "中村橋"),
    ("新宿", "都営新宿線", "新宿三丁目", "京王電鉄京王線", "初台"),
    ("横浜", "東急電鉄東横線", "反町", "横浜高速鉄道みなとみらい21線", "新高島"),
    ("大崎", "りんかい線", "大井町", "JR埼京線", "恵比寿"),
    ("羽沢横浜国大", "相模鉄道相鉄新横浜線", "西谷", "JR横須賀線", "武蔵小杉"),
    # Same operator (or shared track), different official line, same train
    ("京急蒲田", "京浜急行電鉄本線", "梅屋敷", "京浜急行電鉄空港線", "糀谷"),
    ("青砥", "京成電鉄押上線", "京成立石", "京成電鉄本線", "京成高砂"),
    ("京成高砂", "京成電鉄本線", "青砥", "北総鉄道北総線", "新柴又"),
    ("京成高砂", "京成電鉄本線", "青砥", "京成電鉄成田空港線", "東松戸"),
    ("田園調布", "東急電鉄目黒線", "奥沢", "東急電鉄東横線", "多摩川"),
    ("調布", "京王電鉄京王線", "布田", "京王電鉄相模原線", "京王多摩川"),
    ("北野", "京王電鉄京王線", "長沼", "京王電鉄高尾線", "京王片倉"),
    ("新百合ヶ丘", "小田急電鉄小田原線", "百合ヶ丘", "小田急電鉄多摩線", "五月台"),
    ("相模大野", "小田急電鉄小田原線", "町田", "小田急電鉄江ノ島線", "東林間"),
    ("小平", "西武鉄道新宿線", "花小金井", "西武鉄道拝島線", "萩山"),
    ("西谷", "相模鉄道本線", "鶴ヶ峰", "相模鉄道相鉄新横浜線", "羽沢横浜国大"),
    # JR: the network splits by official line name; trains run across
    ("御茶ノ水", "JR総武線", "秋葉原", "JR中央・総武線各駅停車", "水道橋"),  # Chuo-Sobu local
    ("中野", "JR中央・総武線各駅停車", "東中野", "JR中央線", "高円寺"),  # ... on to 三鷹
    ("東京", "JR横須賀線", "新橋", "JR総武線", "新日本橋"),  # 横須賀・総武快速線
    ("立川", "JR中央線", "国立", "JR青梅線", "西立川"),
    ("拝島", "JR青梅線", "昭島", "JR五日市線", "熊川"),
    ("大宮", "JR埼京線", "北与野", "JR川越線", "日進"),
    # 上野東京ライン: 宇都宮線・高崎線 trains run through 東京 onto the 東海道線
    ("東京", "JR宇都宮・高崎線", "上野", "JR東海道線", "新橋"),
    ("大宮", "JR宇都宮・高崎線", "さいたま新都心", "JR高崎線", "宮原"),
    ("大宮", "JR宇都宮・高崎線", "さいたま新都心", "JR宇都宮線", "土呂"),
    ("大宮", "JR湘南新宿ライン", "浦和", "JR高崎線", "宮原"),
    ("大宮", "JR湘南新宿ライン", "浦和", "JR宇都宮線", "土呂"),
    ("横浜", "JR京浜東北線", "東神奈川", "JR根岸線", "桜木町"),
    ("東神奈川", "JR横浜線", "大口", "JR京浜東北線", "横浜"),
    ("西船橋", "JR武蔵野線", "船橋法典", "JR京葉線", "二俣新町"),
    ("大崎", "JR湘南新宿ライン", "恵比寿", "JR横須賀線", "西大井"),  # Shonan-Shinjuku / Sotetsu-JR
)
_THROUGH = {(st, la, fa, lb, tb) for st, x, fx, y, ty in THROUGH_SERVICES
            for la, fa, lb, tb in ((x, fx, y, ty), (y, ty, x, fx))}


@functools.cache
def _load_cached(name: str):
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def _load(name: str):
    """Parsed data file, read once per process (callers must not mutate it)."""
    return _load_cached(name)


def _walk_minutes(km: float) -> float:
    return 2.0 + km * 12.5  # 80 m/min + 2 min buffer


def _haversine_km(p1: list[float], p2: list[float]) -> float:
    lon1, lat1 = p1
    lon2, lat2 = p2
    q1, q2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(q1) * math.cos(q2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


NO_ROUTE = 0xFFFF


def reach_signature() -> str:
    """Of what the one-to-all tables depend on, other than the search itself
    (tests/test_router.py compares a sample of rows with a fresh search)."""
    h = hashlib.md5()
    for name in ("rail_network_full.json", "edge_km_official.json", "station_coords.json"):
        h.update((DATA_DIR / name).read_bytes())
    return h.hexdigest()


def _load_reach(graph: dict) -> tuple[dict[str, int], array] | None:
    """({station: row}, minutes x 10, row by row), or None when the file is
    missing or was built from other data (each table is then searched)."""
    path = DATA_DIR / REACH_FILE
    if not path.exists():
        return None
    head, _, packed = path.read_bytes().partition(b"\n")
    meta = json.loads(head)
    if meta["signature"] != reach_signature() or meta["stations"] != sorted(graph):
        return None
    tenths = array("H")
    tenths.frombytes(zlib.decompress(packed))
    if sys.byteorder == "big":
        tenths.byteswap()
    return {st: i for i, st in enumerate(meta["stations"])}, tenths


class RailRouter:
    def __init__(self) -> None:
        self._graph = self._build_graph()
        network = _load("rail_network_full.json")
        self._line_operator = {name: spec.get("operator", "") for name, spec in network.items()}
        # Walks that would split one operator's journey into two fares where
        # the operator lists its official walking transfers (Tokyo Metro):
        # leaving its train to walk to a station only it serves is allowed
        # only along a listed pair (霞ヶ関 -> 桜田門 is not one: two fares).
        from travel_agent.fares import fare_rate, through_walks

        station_ops: dict[str, set[str]] = {}
        for spec in network.values():
            for st in spec["stations"]:
                station_ops.setdefault(st, set()).add(spec.get("operator", ""))
        self._walk_ok = {}
        for op in {o for ops in station_ops.values() for o in ops}:
            listed = through_walks(op)
            if listed:
                self._walk_ok[op] = listed
        self._station_ops = station_ops
        self._express = {name for name, spec in network.items()
                         if spec.get("category") in EXPRESS_CATEGORIES
                         and name not in NO_EXPRESS_LINES}
        # Hops whose minutes are timetable values already (no express saving).
        self._timetable = {(name, frozenset(pair.split("|"))) for name, spec in network.items()
                           for pair in spec.get("timetable_edges", ())}
        # line -> {station: km}: the fare-rule correction to the 営業キロ of a
        # ride through that station (宇都宮線 trains via 尾久, see
        # tools/build_official_km.py).
        self._pass_through = _load("edge_km_official.json")["_meta"].get("pass_through_km", {})
        self._reach_table = _load_reach(self._graph)
        self._rates = {}  # line -> (minutes' worth of fare to board, and per km)
        for name, op in self._line_operator.items():
            board, per_km = fare_rate(op, name)
            self._rates[name] = (board / YEN_PER_MINUTE, per_km / YEN_PER_MINUTE)
        self._coords = _load("station_coords.json")
        # (station, line) where the line branches: the only places a
        # same-line reversal is possible (a curving line such as Yurikamome's
        # loop must not count as one).
        degree: dict[tuple[str, str], int] = {}
        for name, spec in network.items():
            for a, b, *_ in spec["edges"]:
                degree[(a, name)] = degree.get((a, name), 0) + 1
                degree[(b, name)] = degree.get((b, name), 0) + 1
        self._junctions = {k for k, v in degree.items() if v >= 3}
        self._cache: OrderedDict[tuple[str, str], dict] = OrderedDict()
        self._lock = threading.Lock()
        self._reach_cache: OrderedDict[str, dict[str, float]] = OrderedDict()
        self._shortest_cache: OrderedDict[tuple[str, str, str], tuple | None] = OrderedDict()

    def canonical(self, name: str) -> str | None:
        """The network's spelling of a station name, or None.

        Accepts the common variants a user types: 霞ケ関 / 霞ヶ関 (N02 mixes
        ケ and ヶ), a trailing 駅, and surrounding spaces."""
        name = (name or "").strip()
        if name.endswith("駅") and len(name) > 1:
            name = name[:-1]
        if name in self._graph:
            return name
        for variant in (name.replace("ケ", "ヶ"), name.replace("ヶ", "ケ"),
                        name.replace("ヵ", "カ"), name.replace("カ", "ヵ")):
            if variant in self._graph:
                return variant
        return None

    def has_station(self, name: str) -> bool:
        return self.canonical(name) is not None

    @property
    def stations(self) -> list[str]:
        return sorted(self._graph)

    @staticmethod
    def _build_graph() -> dict[str, list[tuple[str, str, float, float, bool]]]:
        """Adjacency: station -> [(next_station, line, minutes, km, km_official)].

        ``km`` is the official 営業キロ when data/edge_km_official.json has
        it for the edge (``km_official`` True), else geometry kilometres.

        Every edge of every line (branches keep all branches); audited lines
        carry timetable-checked minutes, the rest are distance-calibrated
        estimates. Differently named stations at the same complex are linked
        by walking edges within 0.45 km; same-name stations that are
        separate stations (see tools/build_network.py) within 1 km.
        """
        graph: dict[str, list[tuple[str, str, float, float, bool]]] = {}
        network = _load("rail_network_full.json")
        official = _load("edge_km_official.json")
        for line_name, spec in network.items():
            line_km = official.get(line_name, {})
            for a, b, mins, km in spec["edges"]:
                off = line_km.get(f"{a}|{b}", line_km.get(f"{b}|{a}"))
                exact = off is not None
                km = off if exact else km
                graph.setdefault(a, []).append((b, line_name, mins, km, exact))
                graph.setdefault(b, []).append((a, line_name, mins, km, exact))
        coords = _load("station_coords.json")
        names = sorted(coords)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                d = _haversine_km(coords[a], coords[b])
                if 0 < d <= WALK_RADIUS_KM:
                    graph.setdefault(a, []).append((b, WALK_LINK_LINE, _walk_minutes(d), d, False))
                    graph.setdefault(b, []).append((a, WALK_LINK_LINE, _walk_minutes(d), d, False))
        for a in names:
            m = _SPLIT_NAME.match(a)
            if not m or m.group(1) not in coords:
                continue
            b = m.group(1)
            d = _haversine_km(coords[a], coords[b])
            if WALK_RADIUS_KM < d <= SAME_NAME_WALK_KM:
                graph.setdefault(a, []).append((b, WALK_LINK_LINE, _walk_minutes(d), d, False))
                graph.setdefault(b, []).append((a, WALK_LINK_LINE, _walk_minutes(d), d, False))
        return graph

    def route(self, from_station: str, to_station: str) -> dict:
        from_station = self.canonical(from_station) or from_station
        to_station = self.canonical(to_station) or to_station
        key = (from_station, to_station)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        result = self._route_uncached(from_station, to_station)
        with self._lock:
            self._cache[key] = result
            while len(self._cache) > ROUTE_CACHE_SIZE:  # bounded: the web app is public
                self._cache.popitem(last=False)
        return result

    def _route_uncached(self, from_station: str, to_station: str) -> dict:
        from travel_agent.fares import route_fare

        graph = self._graph
        for s in (from_station, to_station):
            if s not in graph:
                return {"from": from_station, "to": to_station,
                        "error": f"station not in network: {s}"}
        if from_station == to_station:
            # Same keys as a real route, so callers never branch on shape.
            return {"from": from_station, "to": to_station, "legs": [],
                    "transfers": 0, "ride_minutes": 0, "distance_km": 0.0,
                    "distance_estimated": False,
                    "fare": route_fare([]), "total_minutes_approx": 0,
                    "note": "Same station — no travel needed."}
        candidates = []
        seen = set()

        def try_search(transfer_cost: float, with_fare: bool = False, avoid: str = "") -> None:
            edges = self._search(from_station, to_station, transfer_cost, with_fare, avoid)
            key = tuple((e[0], e[1], e[2]) for e in edges or ())
            if edges is not None and key not in seen:
                seen.add(key)
                candidates.append(self._result(from_station, to_station, edges))

        for transfer_cost in SEARCH_TRANSFER_COST:
            try_search(transfer_cost)
        try_search(SEARCH_TRANSFER_COST[0], with_fare=True)
        if candidates:
            best = min(candidates, key=generalised_cost)
            for op in dict.fromkeys(leg["operator"] for leg in best["legs"] if leg["operator"] != "徒歩"):
                try_search(max(SEARCH_TRANSFER_COST), avoid=op)
        c = self._coords
        if from_station in c and to_station in c:
            # Nearby stations (新宿 -> 西武新宿): walking may beat any train.
            d = _haversine_km(c[from_station], c[to_station])
            if d <= SAME_NAME_WALK_KM:
                candidates.append(self._result(from_station, to_station, [
                    (from_station, to_station, WALK_LINK_LINE, _walk_minutes(d), d, False, False)]))
        if not candidates:
            return {"from": from_station, "to": to_station,
                    "error": f"no route: {from_station} -> {to_station}"}
        return min(candidates, key=generalised_cost)

    def _reverses(self, prev: str, here: str, nxt: str) -> bool:
        c = self._coords
        if prev not in c or here not in c or nxt not in c:
            return False
        ax, ay = c[here][0] - c[prev][0], c[here][1] - c[prev][1]
        bx, by = c[nxt][0] - c[here][0], c[nxt][1] - c[here][1]
        na, nb = math.hypot(ax, ay), math.hypot(bx, by)
        return na > 0 and nb > 0 and (ax * bx + ay * by) / (na * nb) < REVERSAL_COS

    def _dijkstra(self, from_station: str, to_station: str | None, transfer_cost: float,
                  ride: dict | None = None, with_fare: bool = False, avoid: str = ""):
        """Core search (see _search). With ``to_station`` None it runs to
        exhaustion; ``ride`` then collects, per state, the reported minutes
        (ride minutes + TRANSFER_PENALTY_MIN per change of train)."""
        operator = self._line_operator
        rates = self._rates if with_fare else {}
        graph = self._graph
        start = (from_station, "", "")
        dist: dict[tuple[str, str, str], float] = {start: 0}
        prev: dict[tuple[str, str, str], tuple] = {}
        if ride is not None:
            ride[start] = 0.0
        pq: list[tuple[float, tuple[str, str, str]]] = [(0, start)]
        goal = None
        while pq:
            d, state = heapq.heappop(pq)
            if d > dist.get(state, float("inf")):
                continue
            station, line_in, came_from = state
            if station == to_station:
                goal = state
                break
            for nxt, line, mins, km, exact in graph[station]:
                walk = line == WALK_LINK_LINE
                if walk and line_in == WALK_LINK_LINE:
                    continue
                if walk:
                    op = operator.get(line_in)
                    if (op in self._walk_ok and self._station_ops.get(nxt) == {op}
                            and frozenset((station, nxt)) not in self._walk_ok[op]):
                        continue  # an unofficial walk between one operator's stations
                    cost, mins_eff, new_train = mins * WALK_WEIGHT, mins, False
                else:
                    if line == line_in:
                        # Same line: a sharp turn is a reversal at a branch
                        # junction (曳舟: 押上 -> スカイツリー), i.e. a new train.
                        # Going straight back (曳舟 -> 東向島 -> 曳舟) is one too.
                        same_train = nxt != came_from and (
                            (station, line) not in self._junctions
                            or not self._reverses(came_from, station, nxt))
                    else:
                        same_train = (station, line_in, came_from, line, nxt) in _THROUGH
                    new_train = not same_train
                    mins_eff = mins
                    if (same_train and line in self._express
                            and (line, frozenset((station, nxt))) not in self._timetable):
                        mins_eff = max(mins - EXPRESS_SAVING_MIN, 0.5)
                    cost = mins_eff
                    if (line, frozenset((station, nxt))) in SHARED_TRACK:
                        cost += TIE_BREAK_MIN
                    if avoid and operator.get(line) == avoid:
                        cost += mins_eff * (AVOID_FACTOR - 1)
                    # Boarding after a walking link is a transfer. In the
                    # searches for other routes, boarding after a walk from the
                    # origin costs only the reported allowance: it finds
                    # "walk to a nearer station on one line" routes, which
                    # then compete on time and fare in generalised_cost.
                    first_walk = ((with_fare or avoid) and line_in == WALK_LINK_LINE
                                  and came_from == from_station)
                    if new_train and line_in:
                        cost += TRANSFER_PENALTY_MIN if first_walk else transfer_cost
                    # A new fare: the first line, or another operator's
                    # (through trains included; they are priced separately).
                    # After a walk the operator ridden before is unknown, so
                    # assume another one.
                    if with_fare:
                        board, per_km = rates[line]
                        cost += per_km * km
                        if not line_in or line_in == WALK_LINK_LINE or operator.get(line) != operator.get(line_in):
                            cost += board
                ns = (nxt, line, station)
                if d + cost < dist.get(ns, float("inf")):
                    dist[ns] = d + cost
                    prev[ns] = (state, line, mins_eff, km, exact, new_train)
                    if ride is not None:
                        boarded_again = new_train and line_in and line_in != WALK_LINK_LINE
                        ride[ns] = ride[state] + mins_eff + (TRANSFER_PENALTY_MIN if boarded_again else 0)
                    heapq.heappush(pq, (d + cost, ns))
        return dist, prev, goal

    def minutes_from(self, from_station: str) -> dict[str, float]:
        """Approximate door-to-door minutes from one station to every
        station, from a single search (transfer cost 10). Used by the
        planner to rank dozens of candidate spots cheaply; the chosen hop is
        then routed in full with route()."""
        from_station = self.canonical(from_station) or from_station
        with self._lock:
            if from_station in self._reach_cache:
                self._reach_cache.move_to_end(from_station)
                return self._reach_cache[from_station]
        table = self._reach_table
        if table is not None and from_station in table[0]:
            index, tenths = table
            n, row = len(index), index[from_station]
            out = {st: m / 10 for st, m in zip(index, tenths[row * n:(row + 1) * n]) if m != NO_ROUTE}
        else:
            out = self.compute_reach(from_station)
        with self._lock:
            self._reach_cache[from_station] = out
            while len(self._reach_cache) > REACH_CACHE_SIZE:
                self._reach_cache.popitem(last=False)
        return out

    def compute_reach(self, from_station: str) -> dict[str, float]:
        """minutes_from, searched now rather than read from REACH_FILE."""
        ride: dict = {}
        dist, _prev, _goal = self._dijkstra(from_station, None, SEARCH_TRANSFER_COST[0], ride)
        best: dict[str, tuple[float, float]] = {}
        for state, cost in dist.items():
            st = state[0]
            if st not in best or cost < best[st][0]:
                best[st] = (cost, ride[state])
        return {st: round(m, 1) for st, (_c, m) in best.items()}

    def _search(self, from_station: str, to_station: str, transfer_cost: float,
                with_fare: bool = False, avoid: str = ""):
        """Dijkstra with a generalised cost over (station, line arrived on,
        previous station):

        - minutes, with EXPRESS_SAVING_MIN off each hop after the first on
          the same train on JR / private lines;
        - ``transfer_cost`` per change of train. Staying on a line, or a
          through service (THROUGH_SERVICES), is not a change -- unless it
          reverses direction at a branch junction (曳舟, 北千住 ...);
        - walking minutes weighted by WALK_WEIGHT, and never two walking
          links in a row (a walk is capped at one link, <= 1 km);
        - ``with_fare``: the approximate fare too, in minutes (see
          YEN_PER_MINUTE); ``avoid``: riding that operator costs
          AVOID_FACTOR times its minutes.
        Returns the edges as (from, to, line, minutes, km, official, new_train).
        """
        dist, prev, goal = self._dijkstra(from_station, to_station, transfer_cost,
                                          with_fare=with_fare, avoid=avoid)
        if goal is None:
            return None
        edges = []
        cur = goal
        while cur in prev:
            pstate, line, mins, km, exact, new_train = prev[cur]
            edges.append((pstate[0], cur[0], line, mins, km, exact, new_train))
            cur = pstate
        edges.reverse()
        return edges

    def shortest_km(self, operator: str, a: str, b: str) -> tuple[float, float] | None:
        """(km, of which official km) of the shortest path from ``a`` to ``b``
        on ``operator``'s lines alone, measured as the fare tables measure it
        (official 営業キロ, calibrated geometry km where none is known).

        For operators that charge on the shortest distance whatever route is
        ridden (Tokyo Metro, Toei, JR East). The operator's through-transfer
        walks (fares.through_walks) are crossed at no distance. None if
        ``b`` cannot be reached that way.
        """
        from travel_agent.fares import GEOMETRY_CALIBRATION, through_walks

        key = (operator, a, b)
        with self._lock:
            if key in self._shortest_cache:
                return self._shortest_cache[key]
        cal = GEOMETRY_CALIBRATION.get(operator, 1.0)
        walks = through_walks(operator)
        best = {a: (0.0, 0.0, 0.0)}  # station -> (fare km, km, official km)
        pq = [(0.0, a)]
        out = None
        while pq:
            d, st = heapq.heappop(pq)
            if d > best[st][0]:
                continue
            if st == b:
                out = (round(best[st][1], 2), round(best[st][2], 2))
                break
            for nxt, line, _mins, km, exact in self._graph.get(st, ()):
                if line == WALK_LINK_LINE and frozenset((st, nxt)) in walks:
                    km, exact = 0.0, True  # a through transfer: no distance charged
                elif self._line_operator.get(line) != operator:
                    continue
                nd = d + (km if exact else km * cal)
                if nd < best.get(nxt, (float("inf"),))[0]:
                    _, k, ko = best[st]
                    best[nxt] = (nd, k + km, ko + (km if exact else 0.0))
                    heapq.heappush(pq, (nd, nxt))
        with self._lock:
            self._shortest_cache[key] = out
            while len(self._shortest_cache) > ROUTE_CACHE_SIZE:
                self._shortest_cache.popitem(last=False)
        return out

    def _result(self, from_station: str, to_station: str, edges: list) -> dict:
        from travel_agent.fares import route_fare

        line_operator = self._line_operator
        legs: list[dict] = []
        for a, b, line, mins, km, exact, new_train in edges:
            if legs and legs[-1]["line"] == line and not new_train:
                fix = self._pass_through.get(line, {}).get(a, 0.0)
                legs[-1]["km"] += fix
                legs[-1]["km_official"] += fix
            if legs and legs[-1]["line"] == line and not new_train:
                legs[-1]["to"] = b
                legs[-1]["stops"] += 1
                legs[-1]["minutes"] += mins
                legs[-1]["km"] += km
                legs[-1]["km_official"] += km if exact else 0.0
            else:
                leg = {"line": line, "from": a, "to": b, "stops": 1,
                       "minutes": mins, "km": km,
                       "km_official": km if exact else 0.0,
                       "operator": "徒歩" if line == WALK_LINK_LINE
                       else line_operator.get(line, "")}
                if legs and not new_train and line != WALK_LINK_LINE:
                    leg["through"] = True  # same train continues onto this line
                legs.append(leg)
        for leg in legs:
            leg["minutes"] = round(leg["minutes"], 1)
            leg["km"] = round(leg["km"], 2)
            leg["km_official"] = round(leg["km_official"], 2)
            # km is the operator's published 営業キロ for every hop, or some
            # hops are our estimate from track geometry.
            leg["km_estimated"] = leg["operator"] != "徒歩" and abs(leg["km"] - leg["km_official"]) > 0.005
        ride = sum(e[3] for e in edges)
        trains = [leg for leg in legs if leg["operator"] != "徒歩"]
        transfers = sum(1 for leg in trains[1:] if not leg.get("through"))
        return {
            "from": from_station,
            "to": to_station,
            "legs": legs,
            "transfers": transfers,
            "ride_minutes": round(ride, 1),
            "distance_km": round(sum(leg["km"] for leg in legs), 1),
            "distance_estimated": any(leg["km_estimated"] for leg in legs),
            "fare": route_fare(legs, shortest_km=self.shortest_km),
            "total_minutes_approx": round(ride + transfers * TRANSFER_PENALTY_MIN),
            "note": ("Times are per-hop estimates (all-stop speeds, less a flat allowance per "
                     "hop for rapid/express trains on JR and private lines) plus a 5 min/transfer "
                     "allowance; not a timetable. Through services (e.g. 京急⇄都営浅草線) count "
                     "as no transfer. km is the operators' 営業キロ for the line ridden; legs with "
                     "km_estimated include hops measured on track geometry. JR charges the "
                     "shortest route: see fare.fare_units for the distance charged."),
        }


def generalised_cost(route: dict) -> float:
    """Rank candidate routes: travel time (which already allows
    TRANSFER_PENALTY_MIN per transfer), plus TRANSFER_DISCOMFORT_MIN of
    discomfort per transfer, plus the fare converted at YEN_PER_MINUTE (unknown fares
    count as zero so an unpriced line is not unfairly avoided)."""
    fare = (route.get("fare") or {}).get("fare_ic_jpy") or 0
    return route["total_minutes_approx"] + TRANSFER_DISCOMFORT_MIN * route["transfers"] + fare / YEN_PER_MINUTE


_ROUTER: RailRouter | None = None
_ROUTER_LOCK = threading.Lock()


def get_router() -> RailRouter:
    global _ROUTER
    if _ROUTER is None:
        with _ROUTER_LOCK:  # the web app may first touch it from a worker thread
            if _ROUTER is None:
                _ROUTER = RailRouter()
    return _ROUTER
