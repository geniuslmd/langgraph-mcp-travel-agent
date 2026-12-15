"""How well known each spot is, for the planner (planner.popularity): the
number of other language editions of Wikipedia that have an article about it
(``wiki_langs``), which tells a flagship sight from a local one, and the
length of the article's prose in characters (``wiki_chars``), which tells
調神社 from a neighbourhood shrine when neither has an article elsewhere.

    python -m tools.add_fame            # fetch what is not cached, then write (network)
    python -m tools.add_fame --offline  # write from the cache only

Read from the language links of the article page itself (/wiki/, allowed by
robots.txt), one request at a time; pages already read are kept in
.cache-wiki/fame.json. An article with no other edition has 0; a spot with
no article of its own has no ``wiki_langs``.

Tier-1 spots: the article of the spot's own name, or the title given in
data/tier1_wiki.json where the name differs. It must be near the spot and be
about it: a redirect to something else (渋谷スカイ -> the building) is not
used unless data/tier1_wiki.json says so. The same file lists the spots
whose own coordinates were wrong and are taken from the article.
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
from html import unescape

from tools.enrich_wiki import ROOT, _get_article, article_coords, lead_from_html
from travel_agent.paths import DATA_DIR
from travel_agent.planner import _spot_gap_m

TIER1 = DATA_DIR / "spots.json"
TIER1_WIKI = DATA_DIR / "tier1_wiki.json"
EXT = DATA_DIR / "spots_extended.json"
CACHE = ROOT / ".cache-wiki" / "fame.json"
NEAR_M = 3000  # 高尾山: the spot is at the foot, the article gives the summit (2.4 km)
SAME_PLACE_M = 300
_LANG = re.compile(r'<li[^>]*class="interlanguage-link interwiki-([\w-]+)')
_PARAGRAPH = re.compile(r"<p[ >].*?</p>", re.S)
_H1 = re.compile(r'<h1 id="firstHeading"[^>]*>(.*?)</h1>', re.S)


def parse(html: str) -> dict:
    h1 = _H1.search(html)
    return {"langs": len(set(_LANG.findall(html))), "coords": article_coords(html),
            "title": re.sub(r"<[^>]+>", "", h1.group(1)) if h1 else "", "lead": lead_from_html(html)[:200],
            "chars": prose_chars(html)}


def prose_chars(html: str) -> int:
    """Characters in the article's paragraphs (not its lists, tables or notes)."""
    text = re.sub(r"<style.*?</style>|<sup.*?</sup>|<[^>]+>", "", " ".join(_PARAGRAPH.findall(html)), flags=re.S)
    return len(re.sub(r"\s+", "", unescape(text)))


def fetch_all(titles: list[str], cache: dict) -> None:
    """``titles`` are "ja:浅草寺"; a missing article is cached as {}."""
    for i, t in enumerate(x for x in titles if cache.get(x) != {} and "chars" not in cache.get(x, ())):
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
    to a section of one, nor through a redirect to the town or temple around
    it (座間公園 -> 座間市, 47 languages)."""
    title = spot["wiki"].split(":", 1)[1].replace("_", " ")
    return "#" not in title and (title == page["title"] or spot["name_ja"] in page["title"] + page["lead"])


def elsewhere(spot: dict, page: dict) -> bool:
    """A link to a namesake far away (松陰神社 in 世田谷 -> the one in 萩)."""
    c = page.get("coords")
    return bool(c) and _spot_gap_m(spot, {"lat": c[0], "lon": c[1]}) > NEAR_M


def apply(tier1: list[dict], ext: list[dict], titles: dict, cache: dict,
          move: tuple[str, ...] = ()) -> dict[str, int]:
    """Writes ``wiki`` / ``wiki_langs``; the tier-1 spots named in ``move``
    also take the article's coordinates. An OSM link to an article about a
    place elsewhere is removed, with its description."""
    stats = {"tier1": 0, "tier2": 0, "wrong_link": 0, "mapped_twice": 0}
    for s in tier1:
        given = titles.get(s["name_ja"])
        page = cache.get(f"ja:{given or s['name_ja']}", {})
        for key in ("wiki", "wiki_langs", "wiki_chars"):
            s.pop(key, None)
        if about(s, page, bool(given)):
            s["wiki"], s["wiki_langs"], s["wiki_chars"] = f"ja:{page['title']}", page["langs"], page["chars"]
            stats["tier1"] += 1
            if s["name_ja"] in move:
                s["lat"], s["lon"] = (round(x, 5) for x in page["coords"])
    by_article: dict[str, dict] = {s["wiki"]: s for s in tier1 if s.get("wiki")}
    for s in ext:
        s.pop("wiki_langs", None)
        s.pop("wiki_chars", None)
        if s.pop("same_article_as", None):
            s["plannable"] = True
        page = cache.get(s.get("wiki") or "")
        if not page or not s.get("plannable"):
            continue
        if elsewhere(s, page):
            for key in ("wiki", "desc_ja", "desc_en", "desc_source", "desc_url"):
                s.pop(key, None)
            stats["wrong_link"] += 1
        elif own_article(s, page):
            s["wiki_langs"], s["wiki_chars"] = page["langs"], page["chars"]
            stats["tier2"] += 1
            # One place mapped twice (かっぱ寺, 曹源寺): plan it once, under
            # the article's own name if an entry has it.
            article = f"ja:{page['title']}"
            first = by_article.setdefault(article, s)
            if first is not s and _spot_gap_m(first, s) <= SAME_PLACE_M:
                if s["name_ja"] == page["title"] and first.get("plannable"):
                    by_article[article], first, s = s, s, first
                s["plannable"], s["same_article_as"] = False, first["name_ja"]
                stats["mapped_twice"] += 1
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    tier1 = json.loads(TIER1.read_text(encoding="utf-8"))
    ext = json.loads(EXT.read_text(encoding="utf-8"))
    given = json.loads(TIER1_WIKI.read_text(encoding="utf-8"))
    titles = given["titles"]
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    if not args.offline:
        want = [f"ja:{titles.get(s['name_ja']) or s['name_ja']}" for s in tier1]
        want += [s["wiki"] for s in ext if (s.get("plannable") or s.get("same_article_as"))
                 and re.match(r"[a-z-]+:", s.get("wiki") or "")]
        fetch_all(list(dict.fromkeys(want)), cache)
    print(apply(tier1, ext, titles, cache, tuple(given["coords_from_article"])))
    TIER1.write_text(json.dumps(tier1, ensure_ascii=False, indent=1), encoding="utf-8")
    EXT.write_text(json.dumps(ext, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    main()
