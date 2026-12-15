"""Parks mapped as OSM multipolygon relations (tools/add_relation_parks.py).

Regression: tools/build_spots_pbf.py reads nodes and ways only, so
大宮公園 (a relation) was missing while 大宮第二公園 next to it was there.
"""
import json

from tools.add_relation_parks import SOURCE, relation_parks
from travel_agent.paths import DATA_DIR

STATIONS = {"大宮公園": (35.9237, 139.6290), "上野": (35.7138, 139.7773)}


def _rel(rid, name, minlat, minlon, maxlat, maxlon, **tags):
    return {"type": "relation", "id": rid, "tags": {"leisure": "park", "name": name, **tags},
            "bounds": {"minlat": minlat, "minlon": minlon, "maxlat": maxlat, "maxlon": maxlon}}


def test_omiya_park_is_in_the_catalogue_and_plannable():
    ext = json.loads((DATA_DIR / "spots_extended.json").read_text(encoding="utf-8"))
    park = [s for s in ext if s["name_ja"] == "大宮公園"]
    assert len(park) == 1
    assert park[0]["station"] == "大宮公園" and park[0]["plannable"] and park[0]["source"] == SOURCE
    assert park[0]["desc_source"] == "Wikipedia"


def test_relation_parks_rules():
    rels = [
        _rel(1, "大宮公園", 35.9156, 139.6277, 35.9224, 139.6354, wikipedia="ja:大宮公園"),
        _rel(2, "大宮公園", 35.9160, 139.6280, 35.9170, 139.6290),  # smaller part of the same park
        _rel(3, "上野公園", 35.7120, 139.7680, 35.7200, 139.7760),  # tier 1 上野恩賜公園 inside
        _rel(4, "遠い公園", 35.10, 139.10, 35.11, 139.11),  # no station within 1.5 km
        {"type": "way", "id": 5, "tags": {"leisure": "park", "name": "道"}, "bounds": rels_b()},
    ]
    curated = [{"name_ja": "上野恩賜公園", "tags": ["park", "nature"], "lat": 35.7148, "lon": 139.7713}]
    out = relation_parks(rels, STATIONS, curated, existing=[])
    assert [s["name_ja"] for s in out] == ["大宮公園"]
    assert out[0]["osm_relation"] == 1 and out[0]["wiki"] == "ja:大宮公園" and out[0]["tier"] == 2
    assert out[0]["cost_jpy"] is None and out[0]["hours"] is None
    # Already in the catalogue under the same name nearby: not added twice.
    assert relation_parks(rels[:1], STATIONS, [], existing=out) == []


def rels_b():
    return {"minlat": 35.92, "minlon": 139.62, "maxlat": 35.93, "maxlon": 139.63}
