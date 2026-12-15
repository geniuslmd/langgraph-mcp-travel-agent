"""Add parks that OpenStreetMap maps as multipolygon relations.

Why this exists: tools/build_spots_pbf.py reads nodes and ways only. Large
parks with holes or several parts are mapped as multipolygon *relations*,
so they were missing from the catalogue: 大宮公園, 新宿中央公園,
所沢航空記念公園, 猿江恩賜公園 and others, while their small neighbours
(大宮第二公園) were in it. Every park outline the curation step already
caches (.cache-osm/osm_park_bounds.json: Overpass ``leisure=park`` ways and
relations with tags and bounding boxes) includes those relations, so they
are added from there with the builder's rules:

- the point is the centre of the relation's bounding box (no member
  geometry is cached); the nearest station within 1.5 km is assigned
  exactly as for nodes and ways;
- several relations with the same name within 1 km are one park, kept as
  the one with the largest outline;
- skipped when the catalogue (tier 1 or 2) already has a spot of the
  same name within 1 km, or when a curated (tier 1) park, garden or nature spot lies inside
  the outline (上野公園 is 上野恩賜公園).

Run after build_spots_pbf and before curate_tier2 (which sizes the parks
and decides what is plannable) and enrich_wiki (descriptions for spots
with a Wikipedia link).

Usage:
    python -m tools.add_relation_parks             # update data/spots_extended.json
    python -m tools.add_relation_parks --report    # list what would be added
Data (c) OpenStreetMap contributors, ODbL.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from tools.build_spots_osm import BBOX, categorise, haversine_m, load_stations, nearest_station

ROOT = Path(__file__).resolve().parent.parent
PARKS = ROOT / ".cache-osm" / "osm_park_bounds.json"
EXT = ROOT / "data" / "spots_extended.json"
SAME_PARK_M = 1000
CURATED_PARK_TAGS = {"park", "garden", "nature"}
SOURCE = "OpenStreetMap (Overpass, multipolygon relation)"


def _centre(b: dict) -> tuple[float, float]:
    return (b["minlat"] + b["maxlat"]) / 2, (b["minlon"] + b["maxlon"]) / 2


def _area(b: dict) -> float:
    return (b["maxlat"] - b["minlat"]) * (b["maxlon"] - b["minlon"])


def _inside(lat: float, lon: float, b: dict, pad: float = 1e-3) -> bool:
    return b["minlat"] - pad <= lat <= b["maxlat"] + pad and b["minlon"] - pad <= lon <= b["maxlon"] + pad


def relation_parks(elements: list[dict], stations: dict, curated: list[dict], existing: list[dict]) -> list[dict]:
    """New tier-2 entries for named park relations missing from ``existing``."""
    rels = [e for e in elements if e.get("type") == "relation" and e.get("bounds")
            and ((e.get("tags") or {}).get("name:ja") or (e.get("tags") or {}).get("name"))]
    rels.sort(key=lambda e: (-_area(e["bounds"]), e["id"]))
    kept: list[tuple[str, float, float]] = []
    out = []
    for el in rels:
        tags = el["tags"]
        name_ja = tags.get("name:ja") or tags["name"]
        cat = categorise(tags)
        if cat is None:
            continue
        lat, lon = _centre(el["bounds"])
        if not (BBOX[0] <= lat <= BBOX[2] and BBOX[1] <= lon <= BBOX[3]):
            continue
        if any(n == name_ja and haversine_m(lat, lon, la, lo) < SAME_PARK_M for n, la, lo in kept):
            continue
        if any(s["name_ja"] == name_ja and haversine_m(lat, lon, s["lat"], s["lon"]) < SAME_PARK_M
               for s in [*existing, *curated]):
            continue
        if any(CURATED_PARK_TAGS & set(c["tags"]) and _inside(c["lat"], c["lon"], el["bounds"], 0)
               for c in curated):
            continue
        best, best_d = nearest_station(lat, lon, stations)
        if best is None:
            continue
        kept.append((name_ja, lat, lon))
        tag_list, stay, _indoor = cat
        out.append({
            "wiki": tags.get("wikipedia") or "",
            "name": tags.get("name:zh") or name_ja,
            "name_ja": name_ja,
            "name_en": tags.get("name:en") or name_ja,
            "area": best,
            "station": best,
            "tags": tag_list,
            "cost_jpy": None,
            "hours": None,
            "stay_min": stay,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "desc_zh": "", "desc_ja": "", "desc_en": "",
            "tier": 2,
            "walk_m_from_station": int(round(best_d)),
            "source": SOURCE,
            "osm_relation": el["id"],
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    if not PARKS.exists():
        raise SystemExit(f"missing {PARKS}: run python -m tools.curate_tier2 first (it caches the outlines)")
    elements = json.loads(PARKS.read_text(encoding="utf-8"))["elements"]
    spots = json.loads(EXT.read_text(encoding="utf-8"))
    curated = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))
    existing = [s for s in spots if s.get("source") != SOURCE]
    new = relation_parks(elements, load_stations(), curated, existing)
    print(f"park relations added: {len(new)} (with a Wikipedia link: {sum(bool(s['wiki']) for s in new)})")
    if args.report:
        for s in new:
            print(f"  {s['name_ja']} @ {s['station']} ({s['walk_m_from_station']} m)")
        return 0
    EXT.write_text(json.dumps(existing + new, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
