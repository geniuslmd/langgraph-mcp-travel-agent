"""Curate the OSM tier-2 catalogue for honest planning.

The raw OSM catalogue (tools/build_spots_pbf.py) is a long tail of named
features. Not all of them are places a day plan can send someone:
zoo enclosures (ソデグロヅル, ニホンザル), rides inside Tokyo Disney Resort,
exhibits inside museums, pocket parks and 児童遊園, and paid venues whose
prices and hours OSM does not record (能楽堂, planetariums).

This pass, run after the build, makes each entry say only what is known:

- ``cost_jpy`` and ``hours`` are null (OSM records neither reliably).
- ``kind`` is the OSM category (park, shrine, temple, worship, viewpoint,
  historic, attraction, artwork, museum, gallery, aquarium, zoo,
  theme_park).
- Features inside a paid venue's polygon (zoo, theme park, museum,
  aquarium; from OSM, cached in .cache-osm/osm_paid_venues.json) are
  dropped -- they are part of the venue, not places of their own.
- ``plannable`` is true only for inherently free, outdoor, always-
  accessible kinds: shrine and temple grounds (not inside a zoo or theme
  park), and parks of meaningful size (OSM outline bounding box >=
  PARK_MIN_M2, from .cache-osm/osm_park_bounds.json, no OSM ``fee`` tag,
  and not a playground / pocket-park / sports-ground / paid-garden name).
  Viewpoints are not plannable: many are paid observation decks in
  buildings (Sunshine 60, Roppongi Hills), and OSM does not say which.
  Everything else stays searchable but never enters a timed plan.
- ``park_m2`` records the outline's bounding-box area when known.
- A spot that is closed to visitors -- OpenStreetMap tags it, or an area
  around it, ``access=private`` or ``no``, or it lies in a military area
  (.cache-osm/osm_closed_areas.json) -- is not plannable and records
  ``closed_area`` (宮中三殿 in the Imperial Palace).
- A spot that is a curated spot mapped again (SAME_PLACE_M, PART_OF_M) is
  not plannable and records ``duplicate_of``.

Usage:
    python -m tools.curate_tier2            # fetch OSM outlines if not cached
    python -m tools.curate_tier2 --offline  # use the cache only
Data (c) OpenStreetMap contributors, ODbL.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache-osm"
SPOTS = ROOT / "data" / "spots_extended.json"
BBOX = (35.45, 139.05, 35.95, 140.05)  # S, W, N, E (same as build_spots_osm)
UA = "travel-agent-demo/0.3 (tier-2 curation)"
# Public Overpass servers whose robots.txt does not rule out automated queries.
ENDPOINTS = ["https://overpass.kumi.systems/api/interpreter",
             "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]

PARK_MIN_M2 = 10_000  # 1 ha: below this a "park" is a playground or pocket park
PLANNABLE_KINDS = {"shrine", "temple", "park"}
VENUE_KINDS = {"zoo", "theme_park", "museum", "aquarium"}
# Park names that signal a playground, pocket park, strip of green, cemetery
# or a typically paid garden -- not a free day-trip destination.
SMALL_OR_PAID_PARK = re.compile(
    r"児童遊園|児童公園|ちびっこ|こども広場|子供広場|遊び場|プレーパーク|ポケット|"
    r"(?<!遊)遊園$|広場$|ひろば$|緑地$|緑道$|空地$|号地$|植樹帯|"
    r"庭園|植物園|動物園|遊園地|霊園|墓地|ゴルフ|運動場|グラウンド|グランド|"
    r"球場|競技場|スタジアム|テニス|BBQ|御苑|後楽園|六義園|百花園|植物公園|昭和記念")

# Shrine/temple names that are not a sight to visit: halls of religious
# organisations (創価学会, 立正佼成会 ...), small branch "教会" and 会館,
# cemeteries, and OSM features whose name lists several places at once
# ("金比羅社; 大鳥社; 稲荷社").
NOT_A_SIGHT = re.compile(
    r"創価学会|立正佼成会|霊友会|真如苑|真光文明|崇教真光|宗教真光|金光教|天理教|生長の家|幸福の科学|PL教団|"
    r"教会(\s|$)|会館|墓地|霊園|墓苑|納骨|斎場|[;；]|"
    # Several shrines listed in one name ("諏訪神社 稲荷神社", "山王社・水神社"):
    # one OSM point for a group of small shrines, not one place to visit.
    r"(神社|社)[\s　・、,]+\S*(神社|社)(?=[\s　・、,]|$)")

# A tier-2 spot that is a curated (tier 1) spot mapped again: of the same
# kind, and within SAME_PLACE_M of it (宮下公園 is ミヤシタパーク, 本殿 is
# 湯島天満宮), or named after it and within PART_OF_M (井の頭恩賜公園（西園）,
# 府中市郷土の森公園). It stays
# searchable but is not planned, so a plan never visits one place twice.
SAME_PLACE_M = 100
PART_OF_M = 1500
SAME_KIND_TAGS = {"park": {"park", "garden", "nature"}, "shrine": {"shrine"}, "temple": {"temple"}}

KIND_BY_TAGS = {
    ("park", "nature", "stroll"): "park", ("shrine", "history"): "shrine", ("temple", "history"): "temple",
    ("history",): "worship", ("viewpoint", "stroll"): "viewpoint", ("history", "stroll"): "historic",
    ("sightseeing",): "attraction", ("art", "stroll"): "artwork", ("museum", "indoor"): "museum",
    ("art_museum", "indoor"): "gallery", ("aquarium", "indoor"): "aquarium", ("sightseeing", "nature"): "zoo",
    ("experience", "sightseeing"): "theme_park",
}

VENUES_Q = """[out:json][timeout:300];
(
 way["tourism"~"^(zoo|theme_park|museum|aquarium)$"]({bbox});
 relation["tourism"~"^(zoo|theme_park|museum|aquarium)$"]({bbox});
);
out tags geom;"""
PARKS_Q = """[out:json][timeout:300];
(
 way["leisure"="park"]({bbox});
 relation["leisure"="park"]({bbox});
);
out tags bb;"""
# Areas and places of worship the public may not enter. Large servers time out
# on this in one go; the parts can be fetched apart and joined in the cache file.
_CLOSED_KEYS = ("landuse", "historic", "leisure", "military", "tourism")
CLOSED_Q = ("[out:json][timeout:600];\n(\n"
            + "".join(f' nwr["amenity"="place_of_worship"]["access"="{v}"]({{bbox}});\n'
                      + "".join(f' wr["{k}"]["access"="{v}"]({{bbox}});\n' for k in _CLOSED_KEYS)
                      for v in ("private", "no"))
            + ' wr["landuse"="military"]({bbox});\n);\nout tags geom;')


def overpass(name: str, template: str, offline: bool) -> dict | None:
    path = CACHE / name
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if offline:
        return None
    CACHE.mkdir(exist_ok=True)
    query = template.format(bbox=",".join(str(x) for x in BBOX))
    for attempt in range(8):
        url = ENDPOINTS[attempt % len(ENDPOINTS)]
        out = subprocess.run(["curl", "-s", "-m", "300", "-X", "POST", url, "-A", UA,
                              "--data-urlencode", f"data={query}"], capture_output=True)
        try:
            data = json.loads(out.stdout)
        except ValueError:
            print(f"{name}: {url} unavailable, retrying", file=sys.stderr)
            time.sleep(15 * (attempt + 1))
            continue
        path.write_text(json.dumps(data), encoding="utf-8")
        return data
    print(f"{name}: Overpass unavailable; continuing without it", file=sys.stderr)
    return None


def _rings(el: dict) -> list[list[tuple[float, float]]]:
    """Closed (lat, lon) rings of a way or a relation's outer members."""
    if el["type"] == "way":
        pts = [(p["lat"], p["lon"]) for p in el.get("geometry") or []]
        return [pts] if len(pts) >= 4 else []
    segs = [[(p["lat"], p["lon"]) for p in m.get("geometry") or []]
            for m in el.get("members", []) if m.get("role") in ("outer", "") and m.get("geometry")]
    rings, cur = [], []
    while segs:
        if not cur:
            cur = segs.pop(0)
        for i, s in enumerate(segs):
            if s[0] == cur[-1]:
                cur += s[1:]
            elif s[-1] == cur[-1]:
                cur += s[::-1][1:]
            else:
                continue
            segs.pop(i)
            break
        else:
            rings.append(cur)
            cur = []
            continue
        if cur[0] == cur[-1]:
            rings.append(cur)
            cur = []
    if cur:
        rings.append(cur)
    return [r for r in rings if len(r) >= 4]


def _inside(lat: float, lon: float, ring: list[tuple[float, float]]) -> bool:
    inside = False
    for (y1, x1), (y2, x2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def closed_areas(closed: dict | None) -> list[tuple[dict, list]]:
    """(tags, ring) of each area the public may not enter; a point (a place
    of worship mapped as a node) is a ring of one."""
    out = []
    for el in (closed or {}).get("elements", []):
        tags = el.get("tags") or {}
        rings = [[(el["lat"], el["lon"])]] if el["type"] == "node" else _rings(el)
        out += [(tags, ring) for ring in rings]
    return out


def closed_by(spot: dict, areas: list[tuple[dict, list]]) -> str | None:
    """The closed area the spot is in (its name, or what it is). A park only
    counts when the area is the park: its position is the centre of an
    outline, which can fall on a neighbour (青山公園 and the base it wraps)."""
    for tags, ring in areas:
        if spot.get("kind") == "park" and tags.get("name") != spot["name_ja"]:
            continue
        if len(ring) == 1:
            hit = tags.get("name") == spot["name_ja"] and _metres(
                spot, {"lat": ring[0][0], "lon": ring[0][1]}) <= SAME_PLACE_M
        else:
            hit = (min(p[0] for p in ring) <= spot["lat"] <= max(p[0] for p in ring)
                   and _inside(spot["lat"], spot["lon"], ring))
        if hit:
            return tags.get("name") or tags.get("landuse") or "access=" + tags.get("access", "private")
    return None


def _bbox_m2(b: dict) -> float:
    h = (b["maxlat"] - b["minlat"]) * 111_320
    w = (b["maxlon"] - b["minlon"]) * 111_320 * math.cos(math.radians((b["maxlat"] + b["minlat"]) / 2))
    return abs(h * w)


def _metres(a: dict, b: dict) -> float:
    dlat = (a["lat"] - b["lat"]) * 111_320
    dlon = (a["lon"] - b["lon"]) * 111_320 * math.cos(math.radians(a["lat"]))
    return math.hypot(dlat, dlon)


def duplicate_of(spot: dict, tier1: list[dict]) -> str | None:
    """Name of the tier-1 spot this tier-2 spot is another mapping of."""
    kinds = SAME_KIND_TAGS.get(spot.get("kind"), set())
    for t in tier1:
        d = _metres(spot, t)
        if not kinds & set(t["tags"]):
            continue
        if d <= SAME_PLACE_M or (d <= PART_OF_M and spot["name_ja"].startswith(t["name_ja"])):
            return t["name_ja"]
    return None


def curate(spots: list[dict], venues: dict | None, parks: dict | None,
           tier1: list[dict] | None = None, closed: dict | None = None) -> tuple[list[dict], dict]:
    closed_rings = closed_areas(closed)
    venue_rings = []
    for el in (venues or {}).get("elements", []):
        for ring in _rings(el):
            lats = [p[0] for p in ring]
            lons = [p[1] for p in ring]
            venue_rings.append(((min(lats), max(lats), min(lons), max(lons)), ring,
                                (el.get("tags") or {}).get("name", "")))
    park_bounds: dict[str, list[dict]] = {}
    paid_parks: set[str] = set()
    for el in (parks or {}).get("elements", []):
        tags = el.get("tags") or {}
        name = tags.get("name:ja") or tags.get("name")
        if name and el.get("bounds"):
            park_bounds.setdefault(name, []).append(el["bounds"])
        if name and tags.get("fee", "no") != "no":
            paid_parks.add(name)

    out, stats = [], {"in": len(spots), "dropped_inside_venue": 0, "plannable": 0, "not_a_sight": 0,
                      "parks_sized": 0, "parks_small": 0, "closed": 0, "duplicate_of_tier1": 0}
    for s in spots:
        s = dict(s)
        kind = s.get("kind") or KIND_BY_TAGS.get(tuple(s["tags"]), "other")
        s["kind"] = kind
        inside_venue = kind not in VENUE_KINDS and any(
            a <= s["lat"] <= b and c <= s["lon"] <= d and _inside(s["lat"], s["lon"], ring)
            for (a, b, c, d), ring, _name in venue_rings)
        if inside_venue and kind not in ("shrine", "temple"):
            stats["dropped_inside_venue"] += 1
            continue
        s["cost_jpy"] = None
        s["hours"] = None
        if kind == "park":
            area = None
            for b in park_bounds.get(s["name_ja"], []):
                if b["minlat"] - 1e-4 <= s["lat"] <= b["maxlat"] + 1e-4 and \
                        b["minlon"] - 1e-4 <= s["lon"] <= b["maxlon"] + 1e-4:
                    area = max(area or 0, _bbox_m2(b))
            s["park_m2"] = int(area) if area is not None else s.get("park_m2")
            if s["park_m2"] is not None:
                stats["parks_sized"] += 1
            # Unknown size counts as small: only parks whose OSM outline
            # shows they are worth a trip enter plans.
            small = (s["park_m2"] is None or s["park_m2"] < PARK_MIN_M2
                     or s["name_ja"] in paid_parks
                     or bool(SMALL_OR_PAID_PARK.search(s["name_ja"])))
            stats["parks_small"] += small
            s["plannable"] = not small
        else:
            # A shrine inside a zoo or theme park is behind the gate.
            not_a_sight = bool(NOT_A_SIGHT.search(s["name_ja"]))
            stats["not_a_sight"] += kind in PLANNABLE_KINDS and not_a_sight
            s["plannable"] = kind in PLANNABLE_KINDS and not inside_venue and not not_a_sight
        if closed is not None:
            s.pop("closed_area", None)
            if s["plannable"] and (area_name := closed_by(s, closed_rings)):
                s["closed_area"] = area_name
        if s.get("closed_area"):  # kept from the last run when the areas are not at hand
            s["plannable"] = False
            stats["closed"] += 1
        dup = duplicate_of(s, tier1 or []) if s["plannable"] else None
        if dup:
            s["plannable"], s["duplicate_of"] = False, dup
            stats["duplicate_of_tier1"] += 1
        stats["plannable"] += s["plannable"]
        out.append(s)
    stats["out"] = len(out)
    return out, stats


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    spots = json.loads(SPOTS.read_text(encoding="utf-8"))
    venues = overpass("osm_paid_venues.json", VENUES_Q, args.offline)
    parks = overpass("osm_park_bounds.json", PARKS_Q, args.offline)
    tier1 = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))
    closed = overpass("osm_closed_areas.json", CLOSED_Q, args.offline)
    curated, stats = curate(spots, venues, parks, tier1, closed)
    for s in curated:
        if s.get("closed_area"):
            print(f"closed to visitors: {s['name_ja']} ({s['station']}), in {s['closed_area']}")
    SPOTS.write_text(json.dumps(curated, ensure_ascii=False, separators=(",", ":")),
                     encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
