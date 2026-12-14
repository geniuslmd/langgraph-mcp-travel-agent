"""Spot catalogue consistency with the station coordinates it was built on."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from build_spots_osm import haversine_m, load_stations, nearest_station  # noqa: E402

EXT = json.loads((ROOT / "data" / "spots_extended.json").read_text(encoding="utf-8"))
COORDS = json.loads((ROOT / "data" / "station_coords.json").read_text(encoding="utf-8"))


def test_tier2_walk_distance_matches_the_assigned_station():
    bad = []
    for s in EXT:
        lon, lat = COORDS[s["station"]]
        d = haversine_m(s["lat"], s["lon"], lat, lon)
        if abs(d - s["walk_m_from_station"]) > 5 or d > 1500:
            bad.append((s["name_ja"], s["station"], s["walk_m_from_station"], round(d)))
    # Regression: spots had been assigned using station coordinates that
    # were off by up to hundreds of km (e.g. spots near Hanno under 中野).
    assert not bad, (len(bad), bad[:5])


def test_tier2_station_is_the_nearest_one_sampled():
    stations = load_stations()
    for s in EXT[::97]:
        best, _ = nearest_station(s["lat"], s["lon"], stations)
        assert best == s["station"], (s["name_ja"], s["station"], best)
