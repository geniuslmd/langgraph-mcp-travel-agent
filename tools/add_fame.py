"""How well known each spot is, abroad and in Japan (planner.popularity):
``wiki_langs``, the number of other language editions of Wikipedia that have
an article about it, and ``wiki_views``, how often its Japanese article was
read in VIEWS_FROM..VIEWS_TO (12 months, readers only, no bots).

    python -m tools.add_fame            # fetch what is not cached, then write (network)
    python -m tools.add_fame --offline  # write from the cache only

Read from the language links of the article page itself (/wiki/, allowed by
robots.txt), one request at a time; pages already read are kept in
.cache-wiki/fame.json. An article with no other edition has 0; a spot with
no article of its own has no ``wiki_langs``.

Page views come from the Wikimedia pageviews API, one request every few
seconds (it answers 429 to a faster unregistered client), and are kept with
their dates in data/wiki_views.json, so ``--offline`` gives the same result
anywhere. Stubs (under STUB_CHARS characters) with no article in another
language are not looked up and have no ``wiki_views``: 44 were, before this
rule, and 38 of them had under 1,000 reads in the year (the most, 1,693).

Tier-1 spots: the article of the spot's own name, or the title given in
data/tier1_wiki.json where the name differs. It must be near the spot and be
about it: a redirect to something else is not used unless
data/tier1_wiki.json says so. The same file lists the spots that are only a
part of what the article is about (東京駅丸の内駅舎 and 東京駅): they keep the
link but not its fame. It also lists the spots whose own coordinates were
wrong and are taken from the article.
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from html import unescape

from tools.enrich_wiki import _GEO, ROOT, _get_article, article_coords, lead_from_html
from travel_agent.paths import DATA_DIR
from travel_agent.planner import _spot_gap_m

TIER1 = DATA_DIR / "spots.json"
TIER1_WIKI = DATA_DIR / "tier1_wiki.json"
EXT = DATA_DIR / "spots_extended.json"
CACHE = ROOT / ".cache-wiki" / "fame.json"
NEAR_M = 3000  # 高尾山: the spot is at the foot, the article gives the summit (2.4 km)
SAME_PLACE_M = 300
VIEWS = DATA_DIR / "wiki_views.json"
STUB_CHARS = 500
VIEWS_FROM, VIEWS_TO = "2025-12", "2026-11"
VIEWS_URL = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/ja.wikipedia.org/all-access/user/"
             "{title}/monthly/{start}01/{end}28")
_LANG = re.compile(r'<li[^>]*class="interlanguage-link interwiki-([\w-]+)')
_JA = re.compile(r'interwiki-ja[ "][^>]*><a [^>]*data-title="([^"]+)"')
_STATION = re.compile(r"([\w・ヶケ]+)駅")
# An article about a town or a district, not about a temple that stands in it.
_A_PLACE = re.compile(r"(町名|地名|大字|駅|市|区|町|村)(である)?$")  # how its first sentence ends
_PARAGRAPH = re.compile(r"<p[ >].*?</p>", re.S)
_H1 = re.compile(r'<h1 id="firstHeading"[^>]*>(.*?)</h1>', re.S)


def parse(html: str) -> dict:
    h1 = _H1.search(html)
    return {"langs": len(set(_LANG.findall(html))), "coords": article_coords(html),
            "title": re.sub(r"<[^>]+>", "", h1.group(1)) if h1 else "", "lead": lead_from_html(html)[:200],
            "chars": prose_chars(html), "sites": [(float(a), float(b)) for a, b in dict.fromkeys(_GEO.findall(html))],
            "stations": sorted(set(_STATION.findall(re.sub(r"<[^>]+>", " ", html)))),
            "ja": unescape(m.group(1)) if (m := _JA.search(html)) else ""}


def prose_chars(html: str) -> int:
    """Characters in the article's paragraphs (not its lists, tables or notes)."""
    text = re.sub(r"<style.*?</style>|<sup.*?</sup>|<[^>]+>", "", " ".join(_PARAGRAPH.findall(html)), flags=re.S)
    return len(re.sub(r"\s+", "", unescape(text)))


def is_stub(page: dict) -> bool:
    return page["langs"] == 0 and page.get("chars", STUB_CHARS) < STUB_CHARS


def fetch_all(titles: list[str], cache: dict, again: bool = False) -> None:
    """``titles`` are "ja:浅草寺"; a missing article is cached as {}.
    ``again``: also pages read before parse() kept their sites and stations."""
    for i, t in enumerate(x for x in titles if x not in cache or again and "sites" not in cache[x]):
        lang, title = t.split(":", 1)
        try:
            cache[t] = parse(_get_article(lang, title))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            cache[t] = {}
        if i % 25 == 0:
            save(cache)
        time.sleep(0.3)
    save(cache)


def fetch_views(titles: list[str], views: dict[str, int]) -> None:
    """Reads of each Japanese title in the window; a page nobody read, or
    that does not exist, is 0."""
    pause = 2.5
    for i, t in enumerate(x for x in titles if x not in views):
        url = VIEWS_URL.format(title=urllib.parse.quote(t.replace(" ", "_"), safe=""),
                               start=VIEWS_FROM.replace("-", ""), end=VIEWS_TO.replace("-", ""))
        req = urllib.request.Request(url, headers={"User-Agent": "travel-agent-demo/0.3 (python urllib)"})
        while t not in views:
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    views[t] = sum(x["views"] for x in json.load(r)["items"])
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    views[t] = 0
                elif e.code == 429 and pause < 10:  # asked to slow down: wait, then keep a slower pace
                    time.sleep(float(e.headers.get("Retry-After") or 60))
                    pause += 0.25
                else:
                    save_views(views)
                    raise
        if i % 10 == 0:
            save_views(views)
        time.sleep(pause)
    save_views(views)


def save_views(views: dict[str, int]) -> None:
    VIEWS.write_text(json.dumps({
        "_meta": {"about": "Reads of each Japanese Wikipedia article, all access methods, user agents only "
                           "(no known bots).", "from": VIEWS_FROM, "to": VIEWS_TO,
                  "source": "Wikimedia pageviews API, per-article, monthly", "by": "python -m tools.add_fame"},
        "views": dict(sorted(views.items()))}, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")


def ja_title(spot: dict, page: dict, part_of: dict) -> str:
    """The Japanese page whose reads are the spot's: its article, or for a
    part of something larger the page of its own name (a redirect)."""
    if spot["name_ja"] in part_of and spot.get("tier", 1) == 1:
        return spot["name_ja"]
    return page["title"] if spot.get("wiki", "ja:").startswith("ja:") else page.get("ja", "")


def save(cache: dict) -> None:
    CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


def about(spot: dict, page: dict, given: bool) -> bool:
    """Whether the page is an article about the tier-1 spot."""
    if not page:
        return False
    if page.get("coords") and _spot_gap_m(spot, {"lat": page["coords"][0], "lon": page["coords"][1]}) > NEAR_M:
        return False
    if given:
        return True
    if page.get("coords"):
        return spot["name_ja"] in page["title"] + page["lead"]
    return page["title"] == spot["name_ja"] and "東京" in page["lead"]  # many articles give no coordinates


def own_article(spot: dict, page: dict) -> bool:
    """Whether an OSM spot's ``wiki`` link leads to an article of its own: not
    to a section of one, nor through a redirect to something around it."""
    title = spot["wiki"].split(":", 1)[1].replace("_", " ")
    return "#" not in title and (title == page["title"] or spot["name_ja"] in page["title"] + page["lead"])


def of_a_town(spot: dict, page: dict) -> bool:
    """A link to the article of the town the spot is in (寶相寺 -> 東駒形,
    座間公園 -> 座間市, 47 languages)."""
    return spot["name_ja"] not in page["title"] and bool(_A_PLACE.search(page["lead"].split("。")[0]))


def _far(spot: dict, coords: tuple[float, float]) -> bool:
    return _spot_gap_m(spot, {"lat": coords[0], "lon": coords[1]}) > NEAR_M


def elsewhere(spot: dict, page: dict) -> bool:
    """A link to a namesake far away (大乗院 in 松戸 -> the one in 加須).

    Not when the article covers several sites and one of them is here
    (松陰神社 in 萩 and in 世田谷 share one), nor when it names the spot's own
    station, which means its coordinates are wrong (原稲荷神社)."""
    if not page.get("coords") or not _far(spot, page["coords"]):
        return False
    station = re.sub(r"（.*", "", spot.get("station", ""))
    return all(_far(spot, c) for c in page.get("sites") or []) and station not in page.get("stations", ())


def sites_shared(spot: dict, page: dict) -> int:
    """How many places the article's readers are divided between: the sites
    it covers when its main one is elsewhere, else 1."""
    return len(page["sites"]) if page.get("coords") and page.get("sites") and _far(spot, page["coords"]) else 1


def apply(tier1: list[dict], ext: list[dict], given: dict, cache: dict, views: dict[str, int]) -> dict[str, int]:
    """Writes ``wiki``, ``wiki_langs`` and ``wiki_views``. ``given`` is
    data/tier1_wiki.json: the tier-1 spots in ``coords_from_article`` also
    take the article's coordinates. An OSM link to an article about a place
    elsewhere, or about the town around it, is removed, with its description."""
    stats = {"tier1": 0, "tier2": 0, "wrong_link": 0, "mapped_twice": 0}
    part_of, titles = given.get("part_of", {}), {**given.get("titles", {}), **given.get("part_of", {})}
    for s in tier1:
        page = cache.get(f"ja:{titles.get(s['name_ja']) or s['name_ja']}", {})
        for key in ("wiki", "wiki_langs", "wiki_views"):
            s.pop(key, None)
        if about(s, page, s["name_ja"] in titles):
            s["wiki"] = f"ja:{page['title']}"
            s["wiki_langs"] = 0 if s["name_ja"] in part_of else page["langs"]
            s["wiki_views"] = views.get(ja_title(s, page, part_of), 0)
            stats["tier1"] += 1
            if s["name_ja"] in given.get("coords_from_article", ()):
                s["lat"], s["lon"] = (round(x, 5) for x in page["coords"])
    by_article: dict[str, dict] = {s["wiki"]: s for s in tier1 if s.get("wiki")}
    for s in ext:
        s.pop("wiki_langs", None)
        s.pop("wiki_views", None)
        if s.pop("same_article_as", None):
            s["plannable"] = True
        page = cache.get(s.get("wiki") or "")
        if not page or not s.get("plannable"):
            continue
        if elsewhere(s, page) or of_a_town(s, page):
            for key in ("wiki", "desc_ja", "desc_en", "desc_source", "desc_url"):
                s.pop(key, None)
            stats["wrong_link"] += 1
        elif own_article(s, page):
            s["wiki_langs"] = page["langs"]
            if ja_title(s, page, part_of) in views:
                s["wiki_views"] = views[ja_title(s, page, part_of)] // sites_shared(s, page)
            stats["tier2"] += 1
            # One place mapped twice (かっぱ寺, 曹源寺): plan it once, under
            # the article's own name if an entry has it. A park mapped in
            # parts (芝公園, 青山公園) is one park: plan its largest part.
            title = ja_title(s, page, {}) or page["title"]
            article = f"ja:{title}"
            first = by_article.setdefault(article, s)
            parts = all("park" in x.get("tags", ()) for x in (s, first))
            if first is not s and (parts or _spot_gap_m(first, s) <= SAME_PLACE_M):
                larger = (s.get("park_m2") or 0) > (first.get("park_m2") or 0)
                if first.get("plannable") and (larger if parts else s["name_ja"] == title):
                    by_article[article], first, s = s, s, first
                s["plannable"], s["same_article_as"] = False, first["name_ja"]
                stats["mapped_twice"] += 1
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--fetch-only", action="store_true", help="fill the caches and stop")
    args = ap.parse_args()
    tier1 = json.loads(TIER1.read_text(encoding="utf-8"))
    ext = json.loads(EXT.read_text(encoding="utf-8"))
    given = json.loads(TIER1_WIKI.read_text(encoding="utf-8"))
    titles = {**given["titles"], **given["part_of"]}
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    views = json.loads(VIEWS.read_text(encoding="utf-8"))["views"] if VIEWS.exists() else {}
    if not args.offline:
        linked = [s for s in ext if (s.get("plannable") or s.get("same_article_as"))
                  and re.match(r"[a-z-]+:", s.get("wiki") or "")]
        fetch_all(list(dict.fromkeys([f"ja:{titles.get(s['name_ja']) or s['name_ja']}" for s in tier1]
                                     + [s["wiki"] for s in linked])), cache)
        fetch_all([s["wiki"] for s in linked if cache[s["wiki"]] and (
            elsewhere(s, cache[s["wiki"]]) or not s["wiki"].startswith("ja:"))], cache, again=True)
        pages = [(s, cache.get(f"ja:{titles.get(s['name_ja']) or s['name_ja']}")) for s in tier1]
        pages = [(s, p) for s, p in pages if about(s, p, s["name_ja"] in titles)]
        pages += [(s, p) for s in linked if (p := cache[s["wiki"]]) and own_article(s, p)
                  and not elsewhere(s, p) and not of_a_town(s, p) and not is_stub(p)]
        fetch_views(list(dict.fromkeys(t for s, p in pages if (t := ja_title(s, p, given["part_of"])))), views)
        if args.fetch_only:
            return
    print(apply(tier1, ext, given, cache, views))
    TIER1.write_text(json.dumps(tier1, ensure_ascii=False, indent=1), encoding="utf-8")
    EXT.write_text(json.dumps(ext, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    main()
