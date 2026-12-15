"""Cleaning of Wikipedia summaries (tools/enrich_wiki.py)."""
import json

from tools import enrich_wiki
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


ARTICLE = """<html><body><div class="mw-parser-output">
<p class="mw-empty-elt"></p>
<table class="infobox"><tr><td>67.8 ha</td></tr></table>
<p><b>大宮公園</b>（おおみやこうえん）は、埼玉県さいたま市にある都市公園である<sup>[1]</sup>。</p>
<p>Second paragraph.</p></div></body></html>"""


def test_lead_paragraph_from_article_html():
    lead = enrich_wiki.lead_from_html(ARTICLE)
    assert lead == "大宮公園（おおみやこうえん）は、埼玉県さいたま市にある都市公園である。"


def test_disambiguation_article_html_gives_nothing():
    html = '<div id="disambigbox"></div><p>大宮公園 - 埼玉県の公園</p>'
    assert enrich_wiki.lead_from_html(html) == ""


def test_fetch_uses_the_article_page_not_the_api(monkeypatch):
    # robots.txt on wikipedia.org disallows /api/ and allows /wiki/.
    seen = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return ARTICLE.encode()

    def fake_urlopen(req, timeout):
        seen.append(req.full_url)
        return Resp()

    monkeypatch.setattr(enrich_wiki.urllib.request, "urlopen", fake_urlopen)
    assert enrich_wiki.fetch_summary("ja", "大宮公園").startswith("大宮公園")
    assert seen and "/wiki/" in seen[0] and "/api/" not in seen[0]


def test_a_title_match_needs_the_articles_own_coordinates(monkeypatch, tmp_path):
    # Regression: 大國魂神社 has no wikipedia tag in OSM and ranked as unknown.
    geo = '<span class="geo">35.6674639; 139.4789417</span>'
    html = f"<body>{geo}<p>大國魂神社（おおくにたまじんじゃ）は、東京都府中市の神社。某神社を合祀する。</p></body>"
    town = f"<body>{geo}<p>宮町（みやまち）は、東京都府中市の町名。</p></body>"
    asked = []

    def article(lang, title):
        asked.append(title)
        return town if title == "宮町稲荷" else html

    monkeypatch.setattr(enrich_wiki, "_get_article", article)
    monkeypatch.setattr(enrich_wiki, "MATCH_CACHE", tmp_path / "m.json")
    monkeypatch.setattr(enrich_wiki.time, "sleep", lambda s: None)
    base = {"plannable": True, "kind": "shrine", "wiki": "", "lat": 35.6675, "lon": 139.4789}
    here = dict(base, name_ja="大國魂神社")
    elsewhere = dict(base, name_ja="某神社", lat=35.70)  # a namesake's article is about another place
    redirect = dict(base, name_ja="宮町稲荷")  # redirects to the town it stands in
    twins = [dict(base, name_ja="稲荷神社"), dict(base, name_ja="稲荷神社", lat=35.8)]  # not a distinctive name
    stats = enrich_wiki.match_titles([here, elsewhere, redirect, *twins])
    assert asked == ["大國魂神社", "某神社", "宮町稲荷"] and stats["matched"] == 1
    assert here["wiki"] == "ja:大國魂神社" and here["wiki_match"] == "title+coordinates" and here["desc_ja"]
    assert not elsewhere["wiki"] and "desc_source" not in elsewhere
    assert not redirect["wiki"]


def test_lead_ignores_paragraphs_inside_the_infobox():
    # Regression: 戸山公園's lead was the coordinates in its infobox.
    html = ("<body><table><tr><td><p>北緯35度42分19秒</p></td></tr></table><figure><p>鳥居と拝殿</p></figure>"
            "<p>戸山公園（とやまこうえん）は、東京都新宿区の都立公園。</p></body>")
    assert enrich_wiki.lead_from_html(html).startswith("戸山公園")
