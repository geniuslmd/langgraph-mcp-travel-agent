"""Build per-edge official 営業キロ (fare kilometres) for the rail network.

Fares in Japan are charged on 営業キロ, the operator's published distance
between stations, not on track geometry. This tool reads the cumulative
営業キロ column of the station tables in Japanese Wikipedia line articles
(which transcribe the operators' published figures), and writes, for every
network edge whose two stations appear in a table for the same operator,
the official distance between them:

    data/edge_km_official.json  {line: {"A|B": km}, "_meta": {...}}

Edges without an official figure keep their geometry kilometres and are
priced with the per-operator calibration in src/fares.py.

A figure is accepted only when it is plausible against the geometry
(official / geometry within [0.8, 1.7], or within 0.8 km for short hops
whose station points are polygon centres) so a mis-parsed table cell cannot
leak into fares. Distances are factual figures; the source article of each line
is recorded in _meta.sources.

Usage:
    python -m tools.build_official_km             # fetch (cached) + build
    python -m tools.build_official_km --offline   # use .cache-wiki only
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache-wiki"
OUT = ROOT / "data" / "edge_km_official.json"
USER_AGENT = "langgraph-mcp-travel-agent/0.3 (fare-distance build; contact via repository)"
RATIO_RANGE = (0.8, 1.7)

# Wikipedia (ja) article -> network operator whose edges it may price.
PAGES: dict[str, str] = {
    "山手線": "東日本旅客鉄道", "京浜東北線": "東日本旅客鉄道", "中央線快速": "東日本旅客鉄道",
    "中央・総武緩行線": "東日本旅客鉄道", "東海道線 (JR東日本)": "東日本旅客鉄道",
    "宇都宮線": "東日本旅客鉄道", "高崎線": "東日本旅客鉄道", "埼京線": "東日本旅客鉄道",
    "横須賀・総武快速線": "東日本旅客鉄道", "常磐快速線": "東日本旅客鉄道",
    "常磐緩行線": "東日本旅客鉄道", "京葉線": "東日本旅客鉄道", "武蔵野線": "東日本旅客鉄道",
    "横浜線": "東日本旅客鉄道", "南武線": "東日本旅客鉄道", "青梅線": "東日本旅客鉄道",
    "五日市線": "東日本旅客鉄道", "八高線": "東日本旅客鉄道", "川越線": "東日本旅客鉄道",
    "相模線": "東日本旅客鉄道", "鶴見線": "東日本旅客鉄道", "根岸線": "東日本旅客鉄道",
    "東京メトロ銀座線": "東京地下鉄", "東京メトロ丸ノ内線": "東京地下鉄",
    "東京メトロ日比谷線": "東京地下鉄", "東京メトロ東西線": "東京地下鉄",
    "東京メトロ千代田線": "東京地下鉄", "東京メトロ有楽町線": "東京地下鉄",
    "東京メトロ半蔵門線": "東京地下鉄", "東京メトロ南北線": "東京地下鉄",
    "東京メトロ副都心線": "東京地下鉄",
    "都営地下鉄浅草線": "東京都", "都営地下鉄三田線": "東京都",
    "都営地下鉄新宿線": "東京都", "都営地下鉄大江戸線": "東京都",
    "京王線": "京王電鉄", "京王井の頭線": "京王電鉄", "京王相模原線": "京王電鉄",
    "京王高尾線": "京王電鉄",
    "小田急小田原線": "小田急電鉄", "小田急多摩線": "小田急電鉄", "小田急江ノ島線": "小田急電鉄",
    "東急東横線": "東急電鉄", "東急田園都市線": "東急電鉄", "東急目黒線": "東急電鉄",
    "東急大井町線": "東急電鉄", "東急池上線": "東急電鉄", "東急多摩川線": "東急電鉄",
    "西武池袋線": "西武鉄道", "西武新宿線": "西武鉄道", "西武拝島線": "西武鉄道",
    "東武東上本線": "東武鉄道", "東武伊勢崎線": "東武鉄道", "東武野田線": "東武鉄道",
    "京急本線": "京浜急行電鉄", "京急空港線": "京浜急行電鉄",
    "京成本線": "京成電鉄", "京成押上線": "京成電鉄", "京成金町線": "京成電鉄",
    "京成松戸線": "新京成電鉄",
    "相鉄本線": "相模鉄道",
    "ゆりかもめ東京臨海新交通臨海線": "ゆりかもめ",
    "東京臨海高速鉄道りんかい線": "東京臨海高速鉄道",
    "東京モノレール羽田空港線": "東京モノレール",
    "首都圏新都市鉄道つくばエクスプレス": "首都圏新都市鉄道",
    "横浜市営地下鉄ブルーライン": "横浜市", "横浜市営地下鉄グリーンライン": "横浜市",
    "多摩都市モノレール線": "多摩都市モノレール",
    "北総鉄道北総線": "北総鉄道", "埼玉高速鉄道線": "埼玉高速鉄道",
}

# 営業キロ set by a fare rule, not by the track ridden (旅客営業規則; the notes
# of the Wikipedia articles 湘南新宿ライン and 宇都宮線, read 2026-12-15).
# 湘南新宿ライン runs 赤羽–池袋 past 田端 (11.3 km) but is charged as by the
# 埼京線, via 十条.
RULE_KM = {("JR湘南新宿ライン", "赤羽", "池袋"): 5.5}
# A ride through (not from or to) the station on the line is charged this
# much more: 宇都宮線 trains take the 尾久 branch, charged as via 田端, 0.2 km
# shorter (大宮–東京 30.3 km, not 30.5).
PASS_THROUGH_KM = {"JR宇都宮・高崎線": {"尾久": -0.2}}

_NUM = re.compile(r"(?<![\d.])(\d{1,3}\.\d)(?![\d.])")
_LINK = re.compile(r"\[\[([^\]|#]+?)駅(?:\s*\([^)\]]*\))?(?:\|[^\]]*)?\]\]")
_SPLIT = re.compile(r"^(.+)（[^）]+）$")


def norm(name: str) -> str:
    return name.replace("ヶ", "ケ").replace("ヵ", "カ").strip()


def fetch(title: str, offline: bool) -> str | None:
    CACHE.mkdir(exist_ok=True)
    path = CACHE / (re.sub(r"[ /]", "_", title) + ".txt")
    if path.exists() and path.stat().st_size > 0:
        return path.read_text(encoding="utf-8")
    if offline:
        return None
    url = ("https://ja.wikipedia.org/w/index.php?action=raw&title="
           + urllib.parse.quote(title))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode("utf-8")
    m = re.match(r"#(?:REDIRECT|転送)\s*\[\[([^\]]+)\]\]", text, re.I)
    if m:
        time.sleep(1)
        return fetch(m.group(1), offline)
    path.write_text(text, encoding="utf-8")
    time.sleep(1)
    return text


def wikitables(text: str) -> list[str]:
    """Top-level {| ... |} blocks (nested tables stay inside their parent)."""
    out, i = [], 0
    while (a := text.find("{|", i)) >= 0:
        depth, j = 0, a
        while j < len(text):
            if text.startswith("{|", j):
                depth += 1
                j += 2
            elif text.startswith("|}", j):
                depth -= 1
                j += 2
                if depth == 0:
                    break
            else:
                j += 1
        out.append(text[a:j])
        i = j
    return out


def cumulative_km(table: str) -> list[tuple[str, float]]:
    """(station, cumulative km) rows of one station table, in table order."""
    if "キロ" not in table[:4000] and "累計" not in table[:4000]:
        return []
    rows = []
    cells: list[list[float]] = []
    for row in re.split(r"\n\|-[^\n]*", table):
        row = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", row, flags=re.S)
        m = _LINK.search(row)
        if not m:
            continue
        nums = []
        for cell in re.split(r"\n\||\|\|", row[m.end():])[:6]:
            cell = re.sub(r"\[\[[^\]]*\]\]", "", cell)
            cell = re.sub(r"\{\{(?!right)[^}]*\}\}", "", cell)
            cell = re.sub(r'(?:style|rowspan|colspan)="?[^"|]*"?', "", cell)
            found = _NUM.findall(cell)
            if found:
                nums.append(float(found[-1]))
        if nums:
            # Station-to-station + cumulative columns: the cumulative is
            # the second; a single number is the cumulative itself.
            rows.append((norm(m.group(1)), nums[1] if len(nums) >= 2 else nums[0]))
            cells.append(nums)
    if len(rows) >= 2 and len(cells[0]) >= 2 and len(cells[1]) >= 2:
        # The first station has no station-to-station figure, so its numbers
        # may be two cumulative columns (大崎: 2.0 from 品川, 0.0 from 大崎).
        # Take the one the second row's own interval starts from.
        step, total = cells[1][:2]
        start = [n for n in cells[0] if abs(total - n - step) < 0.05]
        if start:
            rows[0] = (rows[0][0], start[0])
    if len(rows) >= 2 and rows[0][1] > rows[1][1] and rows[1][1] < 5:
        # Branch tables often print the junction's main-line distance in
        # the first row; the branch itself starts at 0.0 there.
        rows[0] = (rows[0][0], 0.0)
    return _rebase(rows) if len(rows) >= 3 else []


def _rebase(rows: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """One running distance for a table whose cumulative column restarts at
    a section boundary (埼京線: … 池袋 15.4, 板橋 1.8, 十条 3.5, 赤羽 5.5, 北赤羽
    1.5 …), so the hop across the boundary has a distance too. A restart is a
    drop to a positive value the column then climbs from; a column that
    counts down to 0.0 (常磐快速線 north to 日暮里) is left alone."""
    out, offset = [], 0.0
    for i, (name, km) in enumerate(rows):
        if 0 < i < len(rows) - 1 and 0 < km < rows[i - 1][1] and km < rows[i + 1][1]:
            offset += rows[i - 1][1]
        out.append((name, round(offset + km, 1)))
    return out


def plausible(official_km: float, geometry_km: float) -> bool:
    """Guard against mis-parsed cells. Station points are polygon centres, so
    short hops can differ by a few hundred metres in absolute terms."""
    if abs(official_km - geometry_km) <= 0.8:
        return True
    return geometry_km > 0 and RATIO_RANGE[0] <= official_km / geometry_km <= RATIO_RANGE[1]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    network = json.loads((ROOT / "data" / "rail_network_full.json").read_text(encoding="utf-8"))
    tables_by_op: dict[str, list[tuple[str, list[tuple[str, float]]]]] = {}
    for title, op in PAGES.items():
        text = fetch(title, args.offline)
        if not text:
            print(f"skip (not cached): {title}", file=sys.stderr)
            continue
        for tb in wikitables(text):
            rows = cumulative_km(tb)
            if rows:
                tables_by_op.setdefault(op, []).append((title, rows))

    out: dict[str, dict] = {}
    sources: dict[str, set[str]] = {}
    total = matched = rejected = 0
    for line, spec in sorted(network.items()):
        op = spec.get("operator", "")
        for a, b, _mins, geo_km in spec["edges"]:
            total += 1
            if (line, a, b) in RULE_KM:
                matched += 1
                out.setdefault(line, {})[f"{a}|{b}"] = RULE_KM[(line, a, b)]
                continue
            na = norm(_SPLIT.sub(r"\1", a))
            nb = norm(_SPLIT.sub(r"\1", b))
            # Every (table, occurrence of a, occurrence of b): a station can
            # appear twice in one table (loops such as the Oedo line).
            cands = []
            for title, rows in tables_by_op.get(op, []):
                ia = [i for i, (n, _) in enumerate(rows) if n == na]
                ib = [i for i, (n, _) in enumerate(rows) if n == nb]
                for i in ia:
                    for j in ib:
                        km = round(abs(rows[i][1] - rows[j][1]), 1)
                        if km > 0:
                            cands.append((abs(i - j), km, title))
            if not cands:
                continue
            ok = [c for c in cands if plausible(c[1], geo_km)]
            if not ok:
                rejected += 1
                print(f"reject {line} {a}|{b}: official {min(cands)[1]} vs geometry {geo_km:.2f}",
                      file=sys.stderr)
                continue
            _gap, km, title = min(ok)
            matched += 1
            out.setdefault(line, {})[f"{a}|{b}"] = km
            sources.setdefault(line, set()).add(title)
    out["_meta"] = {
        "note": ("Official 営業キロ per network edge, from the cumulative-distance column "
                 "of the station tables in the listed Japanese Wikipedia line articles "
                 "(transcriptions of operator-published figures). Built by "
                 "tools/build_official_km.py; edges not listed keep geometry kilometres."),
        "pass_through_km": PASS_THROUGH_KM,
        "edges_total": total, "edges_official": matched, "rejected_implausible": rejected,
        "sources": {k: sorted(v) for k, v in sorted(sources.items())},
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                   encoding="utf-8")
    print(f"{matched}/{total} edges with official km ({rejected} rejected) -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
