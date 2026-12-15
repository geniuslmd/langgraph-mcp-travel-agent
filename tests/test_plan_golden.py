"""The plan golden-set scorer (eval/plan_golden.py): checks and the fixed split."""
import json

from eval import plan_golden as pg


def _leg(minutes, start, end):
    return {"minutes": minutes, "start": start, "end": end}


def test_split_is_fixed_by_the_seed_and_covers_every_case_once():
    # Cases added after the held-out run are dev cases; the split is of the
    # original 32.
    cases = [c for c in pg.load_cases() if "added" not in c]
    stored = json.loads(pg.SPLIT.read_text(encoding="utf-8"))
    added = stored.pop("dev_added")
    assert pg.make_split(cases) == stored
    assert added == [c["id"] for c in pg.load_cases() if "added" in c]
    assert len(stored["heldout"]) == pg.HELDOUT_N
    assert sorted(stored["dev"] + stored["heldout"]) == sorted(c["id"] for c in cases)


def test_case_ids_are_unique():
    ids = [c["id"] for c in pg.load_cases()]
    assert len(ids) == len(set(ids))


def test_checks():
    case = {"any_of": [["A", "B@x"]], "must_not_include": ["C"], "min_stops": 2,
            "max_hop_min": 20, "max_unknown": 1, "max_travel_share": 0.25}
    a = {"name_ja": "A", "station": "s", "tier": 1}
    b_wrong_station = {"name_ja": "B", "station": "y", "tier": 2}
    c = {"name_ja": "C", "station": "s", "tier": 2, "desc_source": "Wikipedia"}
    good = pg.check(case, [a, c | {"name_ja": "D"}], [_leg(10, 0, 60), _leg(5, 70, 130)])
    assert good == dict.fromkeys(good, True) and len(good) == 6
    bad = pg.check(case, [b_wrong_station, c], [_leg(30, 0, 60), _leg(30, 90, 120)])
    assert not any(bad[k] for k in ("any_of", "must_not_include", "max_hop_min", "max_travel_share"))
    assert bad["min_stops"] and bad["max_unknown"]
    assert pg.check(case, [], [])["min_stops"] is False


def test_the_held_out_set_is_not_scored_twice(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["plan_golden.py", "score", "heldout"])
    monkeypatch.setattr(pg, "score", lambda which: 1 / 0)
    assert pg.main() == 1
    assert "scored once" in capsys.readouterr().err
