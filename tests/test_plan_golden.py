"""The plan golden-set scorer (eval/plan_golden.py): checks and the fixed split."""
import datetime as dt
import hashlib
import json

import pytest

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
    assert good == dict.fromkeys(good, True) and len(good) == 7
    bad = pg.check(case, [b_wrong_station, c], [_leg(30, 0, 60), _leg(30, 90, 120)])
    assert not any(bad[k] for k in ("any_of", "must_not_include", "max_hop_min", "max_travel_share"))
    assert bad["min_stops"] and bad["max_unknown"]
    assert pg.check(case, [], [])["min_stops"] is False


def test_an_empty_plan_fails_unless_the_case_expects_one():
    assert pg.check({"must_not_include": ["C"]}, [], []) == {"planned": False, "must_not_include": True}
    assert pg.check({"expect_empty": True}, [], []) == {"planned": True}
    assert pg.check({"expect_empty": True}, [{"name_ja": "A"}], [_leg(1, 0, 9)]) == {"planned": False}


def test_the_held_out_set_is_not_scored_twice(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["plan_golden.py", "score", "heldout"])
    monkeypatch.setattr(pg, "score", lambda which: 1 / 0)
    assert pg.main() == 1
    assert "scored once" in capsys.readouterr().err


def test_a_case_can_override_the_request(monkeypatch):
    from travel_agent import planner

    seen = {}

    async def fake(_tools, req):
        seen.update(req)
        return {"selected": [], "legs": []}

    monkeypatch.setattr(planner, "build_plan", fake)
    case = {"start": "上野", "tags": ["park"], "max_spots": 2}
    pg.run_case(case)
    assert {k: seen[k] for k in pg.REQUEST} == pg.REQUEST
    pg.run_case(dict(case, date="2026-12-14", budget_jpy=0, start_time="13:00"))
    assert (seen["date"], seen["budget_jpy"], seen["start_time"]) == ("2026-12-14", 0, "13:00")
    assert seen["people"] == pg.REQUEST["people"]


# A made-up sealed set; nothing here comes from the reviewer's file.
FIXTURE = [
    {"id": "x-ueno", "start": "上野", "tags": ["museum"], "max_spots": 2,
     "any_of": [["国立西洋美術館", "東京国立博物館"]]},
    {"id": "x-monday", "start": "上野", "tags": ["museum"], "max_spots": 2, "date": "2026-12-14", "budget_jpy": 0,
     "must_not_include": ["国立西洋美術館"]},
]


@pytest.fixture
def sealed(tmp_path, monkeypatch):
    def write(cases=FIXTURE, frozen_at="abc1234", **changes):
        path = tmp_path / "cases.json"
        path.write_text(json.dumps({"cases": cases}, ensure_ascii=False), encoding="utf-8")
        meta = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "cases": len(cases), "frozen_at": frozen_at}
        (tmp_path / "sealed.json").write_text(json.dumps(meta | changes), encoding="utf-8")
        return path

    for attr, name in (("SEALED", "sealed.json"), ("SEALED_RUN", "run.json"), ("SEALED_REPORT", "report.md")):
        monkeypatch.setattr(pg, attr, tmp_path / name)
    monkeypatch.setattr(pg, "_changed_since", lambda commit: False)
    return write


def _score(monkeypatch, path, *more):
    monkeypatch.setattr("sys.argv", ["plan_golden.py", "score", "sealed", str(path), *more])
    return pg.main()


def test_the_sealed_set_is_scored_once(sealed, monkeypatch, capsys):
    path = sealed()
    assert _score(monkeypatch, path, "--validate") == 0
    assert not pg.SEALED_RUN.exists()
    assert _score(monkeypatch, path) == 0
    report = pg.SEALED_REPORT.read_text(encoding="utf-8")
    assert "| x-ueno | pass |" in report
    assert "x-monday" in report
    pg.SEALED_REPORT.unlink()  # the run record alone is enough to refuse
    assert _score(monkeypatch, path) == 1
    assert "scored once" in capsys.readouterr().err


@pytest.mark.parametrize("kwargs,why", [
    ({"sha256": "0" * 64}, "sha256"), ({"frozen_at": None}, "not frozen"), ({"cases_n": 3}, "3 expected"),
    ({"cases": [dict(FIXTURE[0], max_hops=9)]}, "unknown keys ['max_hops']"),
    ({"cases": [dict(FIXTURE[0], start="無い駅")]}, "x-ueno"),
])
def test_what_the_sealed_scorer_refuses(sealed, monkeypatch, capsys, kwargs, why):
    n = kwargs.pop("cases_n", None)
    path = sealed(**kwargs)
    if n:
        meta = json.loads(pg.SEALED.read_text(encoding="utf-8"))
        pg.SEALED.write_text(json.dumps(meta | {"cases": n}), encoding="utf-8")
    assert _score(monkeypatch, path) == 1
    assert why in capsys.readouterr().err
    assert not pg.SEALED_RUN.exists()


def test_the_sealed_scorer_refuses_a_ranking_changed_after_the_freeze(sealed, monkeypatch, capsys):
    path = sealed()
    monkeypatch.setattr(pg, "_changed_since", lambda commit: True)
    assert _score(monkeypatch, path) == 1
    assert "changed since the freeze" in capsys.readouterr().err


def test_validation_names_sights_the_catalogue_lacks(sealed, monkeypatch, capsys):
    path = sealed([dict(FIXTURE[0], any_of=[["無い美術館", "国立西洋美術館@上野"]])])
    assert _score(monkeypatch, path, "--validate") == 0
    assert "not in the catalogue: x-ueno: 無い美術館\n" in capsys.readouterr().out


def test_renamed_sights_still_match(monkeypatch):
    monkeypatch.setattr(pg, "_renamed", lambda: {"旧名@上野": "新名@上野"})
    assert pg._matches("旧名@上野", {"name_ja": "新名", "station": "上野"})


def test_the_committed_hash_is_the_reviewers():
    meta = json.loads(pg.SEALED.read_text(encoding="utf-8"))
    assert meta["sha256"] == "eba6159be96409f436032c348df08c52c8bce4575050c0a02baa65469b450d54"
    assert meta["cases"] == 24 and dt.date.fromisoformat(meta["hash_committed"])


def test_a_case_may_carry_a_category_label(sealed, monkeypatch):
    assert _score(monkeypatch, sealed([dict(FIXTURE[0], category="museum")]), "--validate") == 0
