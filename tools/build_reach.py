"""Precompute RailRouter.minutes_from for every station (data/reach_minutes.bin).

The planner compares dozens of next stops from each place a plan could be, so
it needs the travel time from many stations to all others; searched on demand
they were most of a plan's running time. Minutes x 10 as little-endian
uint16, one row per station, zlib-compressed after one line of JSON.

Run after any change to the network, its official km, the coordinates, or the
search in rail_router.py: python -m tools.build_reach   (~1 min)
"""
from __future__ import annotations

import json
import sys
import zlib
from array import array

from travel_agent.paths import DATA_DIR
from travel_agent.rail_router import NO_ROUTE, REACH_FILE, get_router, reach_signature


def main() -> None:
    router = get_router()
    stations = sorted(router._graph)
    tenths = array("H")
    for st in stations:
        row = router.compute_reach(st)
        tenths.extend(round(row[x] * 10) if x in row else NO_ROUTE for x in stations)
    if sys.byteorder == "big":
        tenths.byteswap()
    head = json.dumps({"signature": reach_signature(), "stations": stations}, ensure_ascii=False)
    out = DATA_DIR / REACH_FILE
    out.write_bytes(head.encode("utf-8") + b"\n" + zlib.compress(tenths.tobytes(), 9))
    print(f"{len(stations)} stations, {out.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
