"""Shared spot catalogue (src/spots.py): search paging and planner candidates."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import spots as catalogue  # noqa: E402


def test_search_is_paged_and_clamped():
    assert catalogue.search(limit=0)["returned"] == 1
    assert catalogue.search(limit=10_000)["returned"] == catalogue.LIMIT_MAX
    assert catalogue.search(limit="x")["returned"] == catalogue.LIMIT_DEFAULT


def test_search_ranks_curated_spots_first():
    out = catalogue.search(tag="神社")
    tiers = [s["tier"] for s in out["spots"]]
    assert tiers == sorted(tiers) and tiers[0] == 1


def test_near_station_sorts_by_distance():
    out = catalogue.search(near_station="上野", limit=20)
    d = [s["distance_km"] for s in out["spots"]]
    assert d == sorted(d) and d[0] < 0.5


def test_unknown_station_is_an_error():
    assert "error" in catalogue.search(near_station="XYZ")


def test_candidates_cap_tier2_and_keep_every_tier1_match():
    c = catalogue.candidates(["公园"], "新宿", tier2_cap=5)
    tier1 = [s for s in catalogue.all_spots() if s["tier"] == 1 and "公园" in s["tags"]]
    assert sum(s["tier"] == 1 for s in c) == len(tier1)
    assert sum(s["tier"] == 2 for s in c) == 5
    assert all(s["plannable"] for s in c if s["tier"] == 2)
