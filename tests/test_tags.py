"""Tag ids in the data and the API; localised labels for people."""
import asyncio
import json

import pytest

from travel_agent import spots as catalogue
from travel_agent import tags
from travel_agent.paths import DATA_DIR
from travel_agent.planner import PlanRequestError, build_plan


@pytest.mark.parametrize("given", ["museum", "博物館", "博物馆", "Museum", " MUSEUM "])
def test_any_label_normalises_to_the_id(given):
    assert tags.normalize(given) == "museum"


def test_unknown_tag_is_none():
    assert tags.normalize("x" * 10) is None


def test_every_tag_has_three_labels():
    for tag_id, labels in tags.TAGS.items():
        assert set(labels) == set(tags.LANGS), tag_id
        assert all(labels.values())


def test_data_uses_tag_ids_only():
    # Regression: tags were Chinese labels used as ids.
    for name in ("spots.json", "spots_extended.json"):
        used = {t for s in json.loads((DATA_DIR / name).read_text(encoding="utf-8")) for t in s["tags"]}
        assert used <= set(tags.TAGS), (name, used - set(tags.TAGS))


def test_planner_accepts_labels_and_rejects_unknown_tags():
    req = {"start_station": "上野", "budget_jpy": 3000, "people": 1, "assume_rain": False}
    final = asyncio.run(build_plan({}, dict(req, tags=["美術館", "Art"])))
    assert final["tags"] == ["art_museum", "art"]
    with pytest.raises(PlanRequestError, match="unknown interest tag"):
        asyncio.run(build_plan({}, dict(req, tags=["nonsense"])))


def test_search_accepts_labels():
    assert catalogue.search(tag="屋内")["count"] == catalogue.search(tag="indoor")["count"] > 0
    assert "error" in catalogue.search(tag="nonsense")
