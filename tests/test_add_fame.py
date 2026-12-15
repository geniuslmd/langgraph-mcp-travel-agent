"""tools/add_fame.py: language editions read from the article page (mocked)."""
import json

from tools import add_fame

PAGE = """<h1 id="firstHeading" class="x"><span>深大寺</span></h1>
<span class="geo">35.667525; 139.550472</span>
<p>深大寺（じんだいじ）は、東京都調布市にある天台宗の寺院。</p>
<ul><li class="interlanguage-link interwiki-en mw-list-item"><a>English</a></li>
<li class="interlanguage-link interwiki-zh mw-list-item"><a>中文</a></li>
<li class="interlanguage-link interwiki-en mw-list-item"><a>English</a></li></ul>"""
SPOT = {"name_ja": "深大寺", "lat": 35.6675, "lon": 139.5505, "plannable": True}


def test_parse_counts_each_language_once():
    page = add_fame.parse(PAGE)
    assert page["langs"] == 2 and page["title"] == "深大寺" and page["coords"] == (35.667525, 139.550472)


def test_the_article_must_be_about_the_spot():
    page = add_fame.parse(PAGE)
    assert add_fame.about(SPOT, page, given=False)
    assert not add_fame.about(dict(SPOT, lat=35.9), page, given=False)  # a namesake elsewhere
    assert not add_fame.about(dict(SPOT, name_ja="水口"), page, given=False)  # redirect to something else
    assert add_fame.about(dict(SPOT, name_ja="別名"), page, given=True)  # named in data/tier1_wiki.json
    assert not add_fame.about(dict(SPOT, lat=35.9), page, given=True)  # ... but still in the right place
    assert not add_fame.about(SPOT, {}, given=False)
    bare = dict(page, coords=None)  # no coordinates in the article: the title must be the name itself
    assert add_fame.about(SPOT, bare, given=False)
    assert not add_fame.about(dict(SPOT, name_ja="天台宗"), bare, given=False)


def test_apply_writes_tier1_and_plannable_osm_spots():
    cache = {"ja:深大寺": add_fame.parse(PAGE)}
    tier1, ext = [dict(SPOT), dict(SPOT, name_ja="無名")], [dict(SPOT, wiki="ja:深大寺"), dict(SPOT, wiki_langs=9)]
    assert add_fame.apply(tier1, ext, {}, cache, {"深大寺": 5000}) == {"tier1": 1, "tier2": 1, "wrong_link": 0,
                                                          "mapped_twice": 1}
    assert tier1[0]["wiki_views"] == ext[0]["wiki_views"] == 5000
    assert tier1[0]["wiki_langs"] == 2 and "wiki_langs" not in tier1[1]
    assert ext[0]["wiki_langs"] == 2 and "wiki_langs" not in ext[1]
    wrong = [dict(SPOT, lon=139.565)]
    add_fame.apply(wrong, [], {"coords_from_article": ["深大寺"]}, cache, {})
    assert (wrong[0]["lat"], wrong[0]["lon"]) == (35.66752, 139.55047)


def test_one_place_mapped_twice_is_planned_once():
    # Regression: 浅草 + temples visited かっぱ寺 and then 曹源寺, its other name.
    cache = {"ja:別名": add_fame.parse(PAGE), "ja:深大寺": add_fame.parse(PAGE)}
    ext = [dict(SPOT, name_ja="別名", wiki="ja:別名"), dict(SPOT, wiki="ja:深大寺"),
           dict(SPOT, wiki="ja:深大寺", lat=35.68)]
    cache["ja:別名"]["lead"] += "別名。"
    for _ in range(2):  # running it again changes nothing
        stats = add_fame.apply([], ext, {}, cache, {})
        assert [s["plannable"] for s in ext] == [False, True, True] and stats["mapped_twice"] == 1
    assert ext[0]["same_article_as"] == "深大寺"


def test_a_park_mapped_in_parts_is_planned_once():
    # Regression: 武蔵小山 + park planned 芝公園 → 芝公園, 736 m apart, one
    # linked to the Japanese article and the other to the English one.
    en = dict(add_fame.parse(PAGE), title="Jindai-ji", lead="深大寺", ja="深大寺")
    ext = [dict(SPOT, wiki="en:Jindai-ji", tags=["park"], park_m2=32_366),
           dict(SPOT, wiki="ja:深大寺", tags=["park"], park_m2=67_640, lat=35.6735)]
    for _ in range(2):
        add_fame.apply([], ext, {}, {"en:Jindai-ji": en, "ja:深大寺": add_fame.parse(PAGE)}, {})
        assert [s["plannable"] for s in ext] == [False, True]


def test_osm_links_to_something_else_do_not_count():
    # Regression: 座間公園's link redirects to 座間市 (47 languages), and 大乗院
    # in 松戸 is linked to the one in 加須.
    town = {"langs": 47, "coords": None, "title": "座間市", "lead": "座間市（ざまし）は、神奈川県の市。"}
    far = dict(add_fame.parse(PAGE), coords=(34.41, 131.41), sites=[(34.41, 131.41)])
    ext = [dict(SPOT, name_ja="座間公園", wiki="ja:座間公園"), dict(SPOT, wiki="ja:寺#子院"),
           dict(SPOT, wiki="ja:深大寺", desc_ja="x", desc_source="Wikipedia")]
    add_fame.apply([], ext, {}, {"ja:座間公園": town, "ja:寺#子院": town, "ja:深大寺": far}, {})
    assert not any("wiki_langs" in s for s in ext)
    assert "desc_source" not in ext[2] and "wiki" not in ext[2] and "wiki" not in ext[0]


def test_an_article_that_covers_several_sites_is_kept():
    # Regression: 松陰神社's article gives 萩 first and 世田谷 second; the link
    # from 若林 was removed. Its readers are shared between the two.
    page = dict(add_fame.parse(PAGE), coords=(34.41, 131.41), sites=[(34.41, 131.41), (35.6675, 139.5505)])
    ext = [dict(SPOT, wiki="ja:深大寺")]
    assert add_fame.apply([], ext, {}, {"ja:深大寺": page}, {"深大寺": 900})["wrong_link"] == 0
    assert ext[0]["wiki_views"] == 450
    # 原稲荷神社: the article's coordinates are wrong, but it names the station.
    lost = dict(page, sites=[(34.41, 131.41)], stations=["調布"])
    assert not add_fame.elsewhere(dict(SPOT, station="調布"), lost)
    assert add_fame.elsewhere(dict(SPOT, station="松戸"), lost)


def test_parse_reads_sites_stations_and_the_japanese_title():
    html = PAGE + ('<span class="geo">34.4; 131.4</span>調布駅から<li class="interlanguage-link interwiki-ja">'
                   '<a href="x" data-title="芝公園">')
    page = add_fame.parse(html)
    assert page["sites"] == [(35.667525, 139.550472), (34.4, 131.4)] and page["ja"] == "芝公園"
    assert "調布" in page["stations"]
    assert add_fame.ja_title({"name_ja": "x", "tier": 2, "wiki": "en:Shiba Park"}, page, {}) == "芝公園"


def test_a_part_does_not_borrow_the_fame_of_the_whole():
    # Regression: 東京駅丸の内駅舎 had the 37 languages of 東京駅.
    spot = dict(SPOT, name_ja="丸の内駅舎")
    given = {"part_of": {"丸の内駅舎": "深大寺"}}
    add_fame.apply([spot], [], given, {"ja:深大寺": add_fame.parse(PAGE)}, {"深大寺": 9999, "丸の内駅舎": 12})
    assert (spot["wiki"], spot["wiki_langs"], spot["wiki_views"]) == ("ja:深大寺", 0, 12)


def test_the_page_view_window_is_twelve_months_and_stored():
    stored = json.loads(add_fame.VIEWS.read_text(encoding="utf-8"))["_meta"]
    y0, m0, y1, m1 = (int(x) for x in (stored["from"] + "-" + stored["to"]).split("-"))
    assert (y1 - y0) * 12 + m1 - m0 == 11
    assert (stored["from"], stored["to"]) == (add_fame.VIEWS_FROM, add_fame.VIEWS_TO)


def test_shipped_tier1_positions():
    # Regression: 亀戸天神社 was placed 1.5 km and 砧公園 2.8 km from where they are.
    spots = {s["name_ja"]: s for s in json.loads(add_fame.TIER1.read_text(encoding="utf-8"))}
    for name, lat, lon in (("亀戸天神社", 35.7031, 139.8210), ("砧公園", 35.6290, 139.6213),
                           ("東京都庭園美術館", 35.6369, 139.7193), ("旧古河庭園", 35.7430, 139.7467)):
        assert add_fame._spot_gap_m(spots[name], {"lat": lat, "lon": lon}) < 100, name
    assert spots["新宿御苑"]["wiki_langs"] > spots["千鳥ヶ淵"]["wiki_langs"]
