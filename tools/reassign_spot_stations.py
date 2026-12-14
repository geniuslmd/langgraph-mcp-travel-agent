"""Re-assign tier-2 spots to stations after data/station_coords.json changes.

The OSM builders (build_spots_pbf.py / build_spots_osm.py) assign every
spot to its nearest network station within 1.5 km. When station
coordinates change (e.g. the network rebuild that fixed ~90 stations
whose coordinates had been averaged across same-name stations all over
Japan), the assignment must be redone. This applies the builders' exact
rule to the existing catalogue, so no OSM download is needed:

- station = area = nearest station within 1.5 km (build_spots_osm.nearest_station)
- walk_m_from_station = that straight-line distance
- spots with no station within 1.5 km are dropped
- (name_ja, station) duplicates keep the first entry, as in the builders

It also prints the coverage figures quoted in the README.

Usage:
    python tools/reassign_spot_stations.py            # rewrite data/spots_extended.json
    python tools/reassign_spot_stations.py --report   # coverage only, no writes
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_spots_osm import load_stations, nearest_station  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "data" / "spots_extended.json"


def coverage(spots: list[dict], tier1: list[dict]) -> dict:
    network = json.loads((ROOT / "data" / "rail_network_full.json").read_text(encoding="utf-8"))
    stations = {s for v in network.values() for s in v["stations"]}
    t2 = Counter(s["station"] for s in spots)
    both = t2 + Counter(s["station"] for s in tier1)
    return {
        "network_stations": len(stations),
        "tier2_spots": len(spots),
        "tier2_with_wikipedia_desc": sum(1 for s in spots if s.get("desc_source") == "Wikipedia"),
        "stations_with_tier2_spot": sum(1 for s in stations if t2[s] >= 1),
        "stations_with_10plus_tier2": sum(1 for s in stations if t2[s] >= 10),
        "stations_with_any_spot": sum(1 for s in stations if both[s] >= 1),
        "stations_with_10plus_any": sum(1 for s in stations if both[s] >= 10),
    }


def reassign(spots: list[dict], stations: dict[str, tuple[float, float]]) -> tuple[list[dict], dict]:
    kept: list[dict] = []
    seen: set[tuple[str, str]] = set()
    stats = Counter()
    for s in spots:
        best, best_d = nearest_station(s["lat"], s["lon"], stations)
        if best is None:
            stats["dropped_no_station"] += 1
            continue
        if (s["name_ja"], best) in seen:
            stats["dropped_duplicate"] += 1
            continue
        seen.add((s["name_ja"], best))
        if best != s["station"]:
            stats["moved"] += 1
        s = dict(s, station=best, area=best, walk_m_from_station=int(round(best_d)))
        kept.append(s)
    return kept, dict(stats)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--report", action="store_true", help="print coverage only, do not rewrite")
    args = ap.parse_args()
    spots = json.loads(EXT.read_text(encoding="utf-8"))
    tier1 = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))
    if not args.report:
        spots, stats = reassign(spots, load_stations())
        EXT.write_text(json.dumps(spots, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print("reassignment:", stats)
    for k, v in coverage(spots, tier1).items():
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
