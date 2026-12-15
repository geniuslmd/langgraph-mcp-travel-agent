"""Cleaning of Wikipedia summaries (tools/enrich_wiki.py)."""
import json

from tools.enrich_wiki import MAX_CHARS, clean_stored, clean_summary
from travel_agent.paths import DATA_DIR


def test_coordinate_notes_are_removed():
    # Regression: both forms were stored verbatim.
    text = "座標: 北緯35度42分42秒 東経139度42分59秒\n甘泉園公園は、公園である。"
    assert clean_summary(text) == "甘泉園公園は、公園である。"
    assert (clean_summary("白幡池公園は公園である。篠原園地(北緯35.491311度 東経139.626230度)と隣接する。")
            == "白幡池公園は公園である。篠原園地と隣接する。")


def test_long_text_ends_at_a_sentence():
    text = "あ" * 100 + "。" + "い" * 100 + "。"
    assert clean_summary(text) == "あ" * 100 + "。"


def test_without_a_late_sentence_end_it_is_marked():
    out = clean_summary("短い。" + "う" * 300)
    assert len(out) == MAX_CHARS and out.endswith("…")


def test_latin_text_is_not_cut_mid_word():
    out = clean_summary("word " * 60)
    assert out.endswith("word…") and len(out) <= MAX_CHARS


def test_disambiguation_pages_give_nothing():
    text = ("瑞輪寺（ずいりんじ）瑞輪寺 (台東区) - 東京都台東区にある日蓮宗の本山。\n"
            "瑞輪寺 (豊中市) - 大阪府豊中市にある黄檗宗の寺院。")
    assert clean_summary(text) == ""


def test_spacing_left_by_removed_pronunciations():
    assert clean_summary("Okura Museum of Art  is a museum in Tokyo, Japan .") == \
        "Okura Museum of Art is a museum in Tokyo, Japan."
    assert clean_summary("そごう美術館 は、美術館。\n運営は財団。") == "そごう美術館は、美術館。運営は財団。"


def test_stored_text_cut_by_the_old_tool_is_reshortened():
    spots = [{"desc_source": "Wikipedia", "desc_url": "u", "desc_ja": "え。" * 30 + "お" * (MAX_CHARS - 60)},
             {"desc_source": "Wikipedia", "desc_url": "u", "desc_ja": "A (x) - a\nB (y) - b"}]
    stats = clean_stored(spots)
    assert spots[0]["desc_ja"] == "え。" * 30
    assert "desc_source" not in spots[1] and not spots[1]["desc_ja"]
    assert stats == {"changed": 2, "dropped": 1}


def test_shipped_descriptions_are_clean():
    for s in json.loads((DATA_DIR / "spots_extended.json").read_text(encoding="utf-8")):
        for field in ("desc_ja", "desc_en", "desc_zh"):
            text = s.get(field) or ""
            if s.get("desc_source") == "Wikipedia" and text:
                assert clean_stored([dict(s)]) == {"changed": 0, "dropped": 0}, s["name_ja"]
                assert "\n" not in text and "北緯" not in text and len(text) <= MAX_CHARS
