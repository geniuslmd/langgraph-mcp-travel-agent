"""Shared spot catalogue (src/spots.py): search paging and planner candidates."""


from travel_agent import spots as catalogue


def test_search_is_paged_and_clamped():
    assert catalogue.search(limit=0)["returned"] == 1
    assert catalogue.search(limit=10_000)["returned"] == catalogue.LIMIT_MAX
    assert catalogue.search(limit="x")["returned"] == catalogue.LIMIT_DEFAULT


def test_search_ranks_curated_spots_first():
    out = catalogue.search(tag="shrine")
    tiers = [s["tier"] for s in out["spots"]]
    assert tiers == sorted(tiers) and tiers[0] == 1


def test_near_station_sorts_by_distance():
    out = catalogue.search(near_station="上野", limit=20)
    d = [s["distance_km"] for s in out["spots"]]
    assert d == sorted(d) and d[0] < 0.5


def test_unknown_station_is_an_error():
    assert "error" in catalogue.search(near_station="XYZ")


def test_candidates_cap_tier2_and_keep_every_tier1_match():
    c = catalogue.candidates(["park"], "新宿", tier2_cap=5)
    tier1 = [s for s in catalogue.all_spots() if s["tier"] == 1 and "park" in s["tags"]]
    assert sum(s["tier"] == 1 for s in c) == len(tier1)
    tier2 = [s for s in c if s["tier"] == 2]
    assert 5 < len(tier2) <= 5 + catalogue.KNOWN_CAP
    assert all(s["wiki_langs"] for s in tier2[5:])  # beyond the cap, only widely known ones
    assert all(s["plannable"] for s in c if s["tier"] == 2)


def test_a_well_known_temple_is_a_candidate_behind_forty_nearer_ones():
    # Regression: 池上本門寺 was not even considered from 蒲田.
    names = [s["name_ja"] for s in catalogue.candidates(["temple"], "蒲田")]
    assert "池上本門寺" in names
