"""The hand-filled blind truth is validated and scored per stratum."""
import csv
import json

from eval import blind_manual
from travel_agent.paths import ROOT


def _rows():
    with open(ROOT / "eval" / "blind" / "manual_lookup.csv", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_csv_lists_every_blind_pair_without_truth_unfilled():
    pairs = json.loads((ROOT / "eval" / "blind" / "pairs.json").read_text(encoding="utf-8"))["pairs"]
    truth = json.loads((ROOT / "eval" / "blind" / "truth.json").read_text(encoding="utf-8"))["pairs"]
    rows = _rows()
    assert [r["id"] for r in rows] == [p["id"] for p in pairs if p["id"] not in truth]
    assert list(rows[0]) == blind_manual.COLUMNS
    # Nothing was filled in by the project itself (owner's task).
    assert all(not r["fare_ic_jpy"] and not r["source"] and not r["checked"] for r in rows)


def _write(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=blind_manual.COLUMNS)
        w.writeheader()
        w.writerows(rows)


def test_score_uses_frozen_predictions_per_stratum(tmp_path):
    rows = _rows()
    pairs = {p["id"]: p for p in json.loads((ROOT / "eval" / "blind" / "pairs.json").read_text(
        encoding="utf-8"))["pairs"]}
    # A fake fill: two rows equal to the frozen prediction, one off by ¥10.
    for r, delta in zip(rows, (0, 0, 10)):
        r.update(fare_ic_jpy=str(pairs[r["id"]]["predicted"]["fare_ic_jpy"] + delta),
                 source="test fixture", checked="2026-12-15")
    _write(tmp_path / "m.csv", rows)
    out = tmp_path / "score.md"
    assert blind_manual.score(tmp_path / "m.csv", out) == 0
    text = out.read_text(encoding="utf-8")
    assert "exact 2/3**" in text
    stratum = rows[0]["stratum"]
    assert f"| {stratum} | 2/3 |" in text


def test_rows_without_source_or_date_are_refused(tmp_path):
    rows = _rows()
    rows[0].update(fare_ic_jpy="300", source="", checked="2026-12-15")
    rows[1].update(fare_ic_jpy="300", source="x", checked="15/12/2026")
    _write(tmp_path / "m.csv", rows)
    filled, problems = blind_manual.read_filled(tmp_path / "m.csv")
    assert not filled and len(problems) == 2
    assert blind_manual.score(tmp_path / "m.csv", tmp_path / "s.md") == 1
