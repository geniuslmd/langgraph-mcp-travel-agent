"""Build the extended (tier-2) spot catalogue from a Geofabrik PBF extract.

Why this exists: the Overpass API was persistently at capacity (502) on
2026-12-08, so per the user's decision the data comes from the Geofabrik
Kanto extract instead — same OpenStreetMap data, parsed locally with
osmium, no server queue. The Overpass variant (build_spots_osm.py) shares
the categorisation and stays in the repo as the lighter-weight refresh
path for quieter days.

Input:  .cache-osm/kanto-latest.osm.pbf  (download.geofabrik.de/asia/japan)
Output: data/spots_extended.json + coverage report (same schema and
honesty rules as build_spots_osm.py: no invented prices/hours for tier 2,
curated spots win within 300 m, relations are skipped — nodes and ways
cover the overwhelming majority of POIs).

Data © OpenStreetMap contributors, ODbL. Extract © Geofabrik GmbH.
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import osmium  # noqa: E402

from build_spots_osm import BBOX, categorise, haversine_m  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PBF = ROOT / ".cache-osm" / "kanto-latest.osm.pbf"


def in_bbox(lat: float, lon: float) -> bool:
    return BBOX[0] <= lat <= BBOX[2] and BBOX[1] <= lon <= BBOX[3]


def main() -> None:
    if not PBF.exists():
        raise SystemExit(f"missing {PBF} — download the Kanto extract first")
    coords = json.loads((ROOT / "data" / "station_coords.json").read_text(encoding="utf-8"))
    stations = {k: (v[1], v[0]) for k, v in coords.items()
                if BBOX[1] <= v[0] <= BBOX[3] and BBOX[0] <= v[1] <= BBOX[2]}
    curated = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))

    raw: list[tuple[dict, float, float]] = []
    fp = osmium.FileProcessor(str(PBF)).with_locations()
    for obj in fp:
        if obj.is_node():
            tags = dict(obj.tags)
            if not (tags.get("name") or tags.get("name:ja")):
                continue
            if categorise(tags) is None:
                continue
            lat, lon = obj.location.lat, obj.location.lon
            if in_bbox(lat, lon):
                raw.append((tags, lat, lon))
        elif obj.is_way():
            tags = dict(obj.tags)
            if not (tags.get("name") or tags.get("name:ja")):
                continue
            if categorise(tags) is None:
                continue
            pts = [(n.location.lat, n.location.lon) for n in obj.nodes
                   if n.location and n.location.valid()]
            if not pts:
                continue
            lat = sum(p[0] for p in pts) / len(pts)
            lon = sum(p[1] for p in pts) / len(pts)
            if in_bbox(lat, lon):
                raw.append((tags, lat, lon))
    print(f"candidate POIs from PBF: {len(raw)}")

    # Quality gate (added after a spot-check found junk in the long tail):
    # - tourism=artwork is the noisiest category (mailboxes, poles, obscure
    #   street pieces) — keep only pieces with a wikidata/wikipedia link,
    #   i.e. an external notability signal.
    # - an explicit infrastructure denylist for names that are objects,
    #   not places.
    # - names that are only symbols/digits are not places either.
    DENY_SUBSTR = ("電柱", "ポスト", "マンホール", "公衆電話", "自動販売機")
    kept: list[dict] = []
    seen: set[tuple[str, str]] = set()
    kept_points: list[tuple[str, float, float]] = []
    dropped_quality = 0
    for t, lat, lon in raw:
        name_ja = t.get("name:ja") or t.get("name")
        if not name_ja:
            continue
        cat = categorise(t)
        if cat is None:
            continue
        tags, stay, indoor = cat
        if t.get("tourism") == "artwork" and not (t.get("wikidata") or t.get("wikipedia")):
            dropped_quality += 1
            continue
        if any(d in name_ja for d in DENY_SUBSTR):
            dropped_quality += 1
            continue
        if not any(ch.isalnum() or "\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9fff"
                   for ch in name_ja):
            dropped_quality += 1
            continue
        best, best_d = None, 1500.0
        for st, (slat, slon) in stations.items():
            d = haversine_m(lat, lon, slat, slon)
            if d < best_d:
                best, best_d = st, d
        if best is None:
            continue
        key = (name_ja, best)
        if key in seen:
            continue
        seen.add(key)
        if any(n == name_ja and haversine_m(lat, lon, la, lo) < 500
               for n, la, lo in kept_points):
            continue
        if any(c["name_ja"] == name_ja and haversine_m(lat, lon, c["lat"], c["lon"]) < 300
               for c in curated):
            continue
        kept_points.append((name_ja, lat, lon))
        kept.append({
            "wiki": t.get("wikipedia") or "",
            "name": t.get("name:zh") or name_ja,
            "name_ja": name_ja,
            "name_en": t.get("name:en") or name_ja,
            "area": best,
            "station": best,
            "tags": tags,
            "cost_jpy": 0,
            "hours": "" if indoor else "0:00-24:00",
            "stay_min": stay,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "desc_zh": "", "desc_ja": "", "desc_en": "",
            "tier": 2,
            "walk_m_from_station": int(round(best_d)),
            "source": "OpenStreetMap (Geofabrik Kanto extract)",
        })

    out_path = ROOT / "data" / "spots_extended.json"
    out_path.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")

    per_station: dict[str, int] = {}
    for s in kept:
        per_station[s["station"]] = per_station.get(s["station"], 0) + 1
    covered = len(per_station)
    hist = collections.Counter()
    for st in stations:
        n = per_station.get(st, 0)
        hist["0" if n == 0 else "1-2" if n <= 2 else "3-4" if n <= 4 else "5-9" if n <= 9 else "10+"] += 1
    print(f"dropped by quality gate: {dropped_quality}")
    print(f"kept tier-2 spots: {len(kept)}")
    print(f"stations in box: {len(stations)}; with >=1 spot nearby: {covered} ({covered * 100 // len(stations)}%)")
    print("spots-per-station distribution:", dict(sorted(hist.items())))
    print("richest stations:", sorted(per_station.items(), key=lambda kv: -kv[1])[:10])


if __name__ == "__main__":
    main()
