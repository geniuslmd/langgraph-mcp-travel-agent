"""In-process rail router: result schema, validation, caching, walk links."""
from pathlib import Path

import pytest

from travel_agent import rail_router
from travel_agent.rail_router import RailRouter, get_router

ROUTE_KEYS = {"from", "to", "legs", "transfers", "ride_minutes", "distance_km", "distance_estimated",
              "fare", "total_minutes_approx", "note"}


def test_same_station_result_has_the_full_schema():
    same = get_router().route("上野", "上野")
    assert set(same) == ROUTE_KEYS
    assert same["distance_km"] == 0 and same["total_minutes_approx"] == 0
    assert set(get_router().route("上野", "浅草")) == ROUTE_KEYS


@pytest.mark.parametrize("a,b", [("XYZ", "新宿"), ("新宿", "XYZ"), ("XYZ", "XYZ")])
def test_unknown_station_is_an_error_even_for_same_name(a, b):
    out = get_router().route(a, b)
    assert out["error"] == "station not in network: XYZ"
    assert not get_router().has_station("XYZ") and get_router().has_station("新宿")


def test_routes_do_not_reparse_data_files(monkeypatch):
    router = RailRouter()

    def boom(*_args, **_kwargs):
        raise AssertionError("data file read during routing")

    monkeypatch.setattr(Path, "read_text", boom)
    out = router._route_uncached("高尾", "成田空港" if router.has_station("成田空港") else "京成高砂")
    assert "error" not in out


def test_split_same_name_stations_are_linked_by_walking():
    out = get_router().route("浅草（つくばエクスプレス）", "浅草")
    assert [leg["line"] for leg in out["legs"]] == [rail_router.WALK_LINK_LINE]
    assert 8 <= out["total_minutes_approx"] <= 12  # ~600 m on foot
    # The TX is not a same-station transfer from the Ginza line any more:
    # a route that rides it to 浅草 must show the walk to the other station.
    legs = get_router().route("秋葉原", "浅草")["legs"]
    for i, leg in enumerate(legs):
        if "つくば" in leg["line"]:
            assert legs[i + 1]["line"] == rail_router.WALK_LINK_LINE, legs


def test_search_spots_parses_the_catalogue_once(monkeypatch):
    from travel_agent import local_server

    first = local_server.search_spots(tag="indoor")
    assert first["count"] > 0

    def boom(*_args, **_kwargs):
        raise AssertionError("spot file re-read on a search_spots call")

    # Regression: the 8 MB tier-2 file was parsed on every call.
    monkeypatch.setattr(Path, "read_text", boom)
    assert local_server.search_spots(tag="indoor")["count"] == first["count"]
    assert local_server.station_lines(station="新宿")["lines"]


def test_every_station_is_reachable():
    # Regression: the bounding box cut the Tobu Ogose line off at both
    # junctions, leaving a 5-station island (~1% of random station pairs
    # had no route at all).
    # Connectivity over the router's own graph (rail + walking links); a
    # full route per station would take ~50 ms x 1,000.
    router = get_router()
    seen, todo = {"新宿"}, ["新宿"]
    while todo:
        for nxt, *_ in router._graph[todo.pop()]:
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    unreachable = sorted(set(router.stations) - seen)
    assert not unreachable, unreachable
    assert "error" not in router.route("新宿", "高麗川")


def test_minutes_from_matches_point_to_point_routes():
    from travel_agent import rail_router
    r = rail_router.get_router()
    reach = r.minutes_from("新宿")
    assert reach["新宿"] == 0
    for to in ("東京", "浅草", "吉祥寺", "横浜"):
        assert abs(reach[to] - r.route("新宿", to)["total_minutes_approx"]) <= 6, to


def test_route_cache_is_bounded(monkeypatch):
    # The web app is public: an unbounded memo is a memory leak.
    from travel_agent import rail_router
    r = rail_router.RailRouter()
    monkeypatch.setattr(rail_router, "ROUTE_CACHE_SIZE", 3)
    monkeypatch.setattr(rail_router, "REACH_CACHE_SIZE", 2)
    for to in ("東京", "浅草", "上野", "品川", "渋谷"):
        r.route("新宿", to)
        r.minutes_from(to)
    assert len(r._cache) == 3 and len(r._reach_cache) == 2


def test_the_precomputed_reach_table_matches_the_search():
    # data/reach_minutes.bin must be rebuilt (python -m tools.build_reach)
    # after a change to the network or to the search.
    r = get_router()
    assert r._reach_table is not None, "stale or missing: python -m tools.build_reach"
    for st in ("新宿", "柏", "調布", "羽田空港第1・第2ターミナル", "横浜", "奥多摩"):
        if r.has_station(st):
            assert r.minutes_from(st) == r.compute_reach(st), st


def test_reach_is_searched_when_the_table_is_for_other_data(monkeypatch):
    from travel_agent import rail_router

    graph = get_router()._graph
    assert rail_router._load_reach(graph) is not None
    assert rail_router._load_reach({**graph, "新駅": []}) is None
    monkeypatch.setattr(rail_router, "reach_signature", lambda: "other")
    assert rail_router._load_reach(graph) is None
