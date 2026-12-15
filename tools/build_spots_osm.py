"""Build the extended (tier-2) spot catalogue from OpenStreetMap.

The curated 128 spots in data/spots.json are hand-checked (prices, hours,
descriptions). That does not scale to a whole metropolis, so the long tail
comes from OSM via Overpass: every named museum / gallery / viewpoint /
zoo / aquarium / attraction / place of worship / park / historic site in
the greater-Tokyo bbox, assigned to its nearest station in our rail
network (<= 1.5 km). Names use OSM's name / name:ja / name:en / name:zh
tags — real multilingual data, not machine translation.

Honesty rules:
- Tier-2 spots carry NO invented prices or hours. Outdoor categories are
  treated as always open; indoor ones get hours="" (unknown) and the
  timed planner excludes them (see planner.select_candidates) — they are
  still searchable and shown as nearby options.
- A curated spot wins over an OSM duplicate within 300 m.

Raw Overpass responses are cached under /tmp (osm_tourism.json,
osm_parks.json); delete them to force a refetch.

Output: data/spots_extended.json + a coverage report on stdout.
Data © OpenStreetMap contributors, ODbL.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BBOX = (35.45, 139.05, 35.95, 140.05)  # S, W, N, E — greater Tokyo
UA = "langgraph-mcp-travel-agent/0.2 (personal project; github geniuslmd)"

QUERIES = {
    "osm_museums.json": 'nwr["tourism"~"museum|gallery|aquarium|zoo"]{bbox};',
    "osm_sights.json": 'nwr["tourism"~"attraction|viewpoint|theme_park|artwork"]{bbox};',
    "osm_historic.json": 'nwr["historic"~"castle|monument|memorial|ruins|building"]{bbox};',
    "osm_worship.json": 'nwr["amenity"="place_of_worship"]{bbox};',
    "osm_parks.json": 'nwr["leisure"="park"]{bbox};',
}

# category -> (tags, stay_min, indoor)
def categorise(t: dict) -> tuple[list[str], int, bool] | None:
    tourism = t.get("tourism")
    if tourism == "museum":
        return ["museum", "indoor"], 90, True
    if tourism == "gallery":
        return ["art_museum", "indoor"], 60, True
    if tourism == "aquarium":
        return ["aquarium", "indoor"], 90, True
    if tourism == "zoo":
        return ["sightseeing", "nature"], 120, False
    if tourism == "theme_park":
        return ["experience", "sightseeing"], 180, False
    if tourism == "viewpoint":
        return ["viewpoint", "stroll"], 30, False
    if tourism == "artwork":
        return ["art", "stroll"], 15, False
    if tourism == "attraction":
        return ["sightseeing"], 45, False
    if t.get("amenity") == "place_of_worship":
        religion = t.get("religion", "")
        if religion == "shinto":
            return ["shrine", "history"], 30, False
        if religion == "buddhist":
            return ["temple", "history"], 30, False
        return ["history"], 30, False
    if t.get("leisure") == "park":
        return ["park", "nature", "stroll"], 45, False
    if t.get("historic"):
        return ["history", "stroll"], 30, False
    return None


def fetch(fname: str, body_tpl: str) -> dict:
    cache = ROOT / ".cache-osm" / fname
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    bbox = ",".join(str(x) for x in BBOX)
    query = f"[out:json][timeout:600];\n(\n{body_tpl.format(bbox=f'({bbox})')}\n);\nout center tags;"
    print(f"fetching {fname} from Overpass ...", file=sys.stderr)
    qfile = ROOT / ".cache-osm" / (fname + ".query")
    qfile.write_text(query, encoding="utf-8")
    import time as _time
    endpoints = ["https://overpass-api.de/api/interpreter",
                 "https://lz4.overpass-api.de/api/interpreter",
                 "https://overpass.kumi.systems/api/interpreter",
                 "https://overpass.nchc.org.tw/api/interpreter"]
    data = None
    last_err = ""
    for attempt in range(6):
        url = endpoints[attempt % len(endpoints)]
        out = subprocess.run(
            ["curl", "-s", "-m", "900", "-X", "POST", url,
             "-A", UA, "-H", "Accept: application/json",
             "--data-urlencode", f"data@{qfile}"],
            capture_output=True,
        )
        try:
            data = json.loads(out.stdout)
            break
        except Exception:
            last_err = out.stdout[:200].decode("utf-8", "replace")
            print(f"attempt {attempt + 1} via {url} failed: {last_err!r}; backing off", file=sys.stderr)
            _time.sleep(30 * (attempt + 1))
    if data is None:
        raise RuntimeError(f"Overpass fetch failed for {fname}: {last_err}")
    cache.write_text(json.dumps(data), encoding="utf-8")
    return data


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a)) * 1000


MAX_WALK_M = 1500.0


def load_stations() -> dict[str, tuple[float, float]]:
    """Station -> (lat, lon) for every network station inside BBOX."""
    coords = json.loads((ROOT / "data" / "station_coords.json").read_text(encoding="utf-8"))
    # station_coords values are [lon, lat]; keep only the greater-Tokyo box
    return {k: (v[1], v[0]) for k, v in coords.items()
            if BBOX[1] <= v[0] <= BBOX[3] and BBOX[0] <= v[1] <= BBOX[2]}


def nearest_station(lat: float, lon: float, stations: dict[str, tuple[float, float]],
                    max_m: float = MAX_WALK_M) -> tuple[str | None, float]:
    """Nearest station within max_m metres (ties: first in sorted order)."""
    best, best_d = None, max_m
    for st in sorted(stations):
        slat, slon = stations[st]
        d = haversine_m(lat, lon, slat, slon)
        if d < best_d:
            best, best_d = st, d
    return best, best_d


def main() -> None:
    stations = load_stations()
    curated = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))

    elements: list[dict] = []
    for fname, tpl in QUERIES.items():
        elements.extend(fetch(fname, tpl)["elements"])
    print(f"raw elements: {len(elements)}")

    kept: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for el in elements:
        t = el.get("tags") or {}
        name_ja = t.get("name:ja") or t.get("name")
        if not name_ja:
            continue
        cat = categorise(t)
        if cat is None:
            continue
        tags, stay, indoor = cat
        if el["type"] == "node":
            lat, lon = el["lat"], el["lon"]
        else:
            c = el.get("center")
            if not c:
                continue
            lat, lon = c["lat"], c["lon"]
        best, best_d = nearest_station(lat, lon, stations)
        if best is None:
            continue
        key = (name_ja, best)
        if key in seen:
            continue
        seen.add(key)
        # curated wins within 300 m
        if any(c["name_ja"] == name_ja and haversine_m(lat, lon, c["lat"], c["lon"]) < 300
               for c in curated):
            continue
        kept.append({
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
            "source": "OpenStreetMap",
        })

    out_path = ROOT / "data" / "spots_extended.json"
    out_path.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")

    per_station: dict[str, int] = {}
    for s in kept:
        per_station[s["station"]] = per_station.get(s["station"], 0) + 1
    total_stations = len(stations)
    covered = len(per_station)
    import collections
    hist = collections.Counter()
    for st in stations:
        n = per_station.get(st, 0)
        hist["0" if n == 0 else "1-2" if n <= 2 else "3-4" if n <= 4 else "5-9" if n <= 9 else "10+"] += 1
    print(f"kept tier-2 spots: {len(kept)}")
    print(f"stations in box: {total_stations}; with >=1 spot nearby: {covered} ({covered * 100 // total_stations}%)")
    print("spots-per-station distribution:", dict(sorted(hist.items())))
    top = sorted(per_station.items(), key=lambda kv: -kv[1])[:10]
    print("richest stations:", top)


if __name__ == "__main__":
    main()
