"""Fill tier-2 descriptions from Wikipedia summaries — real text only.

The PBF builder records each spot's OSM `wikipedia` tag (e.g. "ja:浅草寺")
in the `wiki` field. For those spots we fetch the article page (robots.txt
allows /wiki/ and disallows /api/) and store its lead paragraph as the
description in that language. Spots without a
Wikipedia link keep empty descriptions: nothing is generated, translated,
or paraphrased by a model. Summaries are © their Wikipedia authors,
CC BY-SA 4.0, and are cleaned and shortened (a modification, see
clean_summary): coordinate notes are removed, and text longer than
MAX_CHARS is cut at the last full sentence, or else marked with "…".
Disambiguation pages (a list of other places with the same name) are not
used.
Attribution is stored per spot: `desc_source` ("Wikipedia") and `desc_url`
(the article URL, whose history page lists the authors); see DATA_LICENSE.md.

Usage:
    python -m tools.enrich_wiki                  # fetch missing summaries (network)
    python -m tools.enrich_wiki --backfill-urls  # add desc_url to existing ones (offline)
    python -m tools.enrich_wiki --clean          # re-clean stored descriptions (offline)
    python -m tools.enrich_wiki --source "OpenStreetMap (Overpass, multipolygon relation)"
    python -m tools.enrich_wiki --match-titles   # link spots OSM has no wikipedia tag for (network)

--match-titles: many well-known places have no ``wikipedia`` tag in OSM
(大國魂神社), which made them look unknown to the planner. For every plannable
spot without one whose name is unique in the catalogue, the article of
exactly that name is read; it is taken as the spot's article only if its own
coordinates are within MATCH_M of the spot, so a namesake elsewhere never
matches, and its lead names the spot, so a redirect to the district or
building around it (小黒公園 -> the town 荏田北) does not count either. Such links
carry ``wiki_match: "title+coordinates"``.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from html.parser import HTMLParser

from travel_agent.paths import DATA_DIR, ROOT

EXT = DATA_DIR / "spots_extended.json"
FIELD = {"ja": "desc_ja", "en": "desc_en", "zh": "desc_zh"}
MAX_CHARS = 140
ELLIPSIS = "…"
# Keep at least this share of MAX_CHARS when cutting back to a sentence end.
MIN_SENTENCE_SHARE = 0.4

_COORD_LINE = re.compile(r"^\s*座標\s*[:：][^\n]*(\n|$)")
_COORD_PAREN = re.compile(r"\s*[（(]\s*(北緯|南緯|[0-9.]+°)[^（()）]*[)）]")
# "瑞輪寺 (台東区) - 東京都台東区にある…" lines: a disambiguation list.
_DISAMBIG_LINE = re.compile(r"^.+\s[（(][^)）]+[)）]\s-\s", re.MULTILINE)
_SENTENCE_END = re.compile(r"[。！？]|[.!?](?=\s|$)")
_CJK = r"[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]"


def is_disambiguation(text: str) -> bool:
    """A list of same-named places rather than an article about this one."""
    return len(_DISAMBIG_LINE.findall(text)) >= 2 or "本項にて解説" in text


def clean_summary(text: str, max_chars: int = MAX_CHARS, cut: bool | None = None) -> str:
    """Tidy a Wikipedia summary and shorten it to at most ``max_chars``.

    Removes coordinate notes ("座標: 北緯…", "(北緯35.49度 東経139.62度)"),
    joins lines, and drops the stray spaces left where the summary API
    removed a pronunciation. Text that is (or, with ``cut=True``, already
    was) longer than ``max_chars`` ends at its last full sentence, or with
    "…" if that would keep too little. Returns "" for disambiguation pages.
    """
    if is_disambiguation(text):
        return ""
    text = _COORD_LINE.sub("", text.strip())
    text = _COORD_PAREN.sub("", text)
    text = re.sub(rf"(?<={_CJK})\s*\n\s*|\s*\n\s*(?={_CJK})", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(rf"(?<={_CJK}) (?={_CJK})", "", text)
    text = re.sub(r" ([,.;:])", r"\1", text)
    if cut is None:
        cut = len(text) > max_chars
    if not cut:
        return text
    head = text[:max_chars]
    if _SENTENCE_END.fullmatch(head[-1:]) and len(text) <= max_chars:
        return head
    ends = [m.end() for m in _SENTENCE_END.finditer(head)]
    if ends and ends[-1] >= max_chars * MIN_SENTENCE_SHARE:
        return head[:ends[-1]]
    head = head[:max_chars - len(ELLIPSIS)]
    if not re.search(f"{_CJK}$", head) and " " in head:
        head = head.rsplit(" ", 1)[0]  # Latin text: do not split a word
    return head.rstrip(" 、,;:") + ELLIPSIS


def clean_stored(spots: list[dict]) -> dict[str, int]:
    """Re-clean descriptions stored by an earlier run, which kept the first
    MAX_CHARS characters as-is (so a text of exactly that length was cut)."""
    stats = {"changed": 0, "dropped": 0}
    for s in spots:
        if s.get("desc_source") != "Wikipedia":
            continue
        for field in FIELD.values():
            old = s.get(field)
            if not old:
                continue
            new = clean_summary(old, cut=len(old) >= MAX_CHARS and not _SENTENCE_END.fullmatch(old[-1]))
            if new != old:
                stats["changed"] += 1
                s[field] = new
        if not any(s.get(f) for f in FIELD.values()):
            stats["dropped"] += 1
            for key in ("desc_source", "desc_url"):
                s.pop(key, None)
    return stats


def article_url(wiki: str) -> str:
    """OSM wikipedia tag "ja:浅草寺" -> https://ja.wikipedia.org/wiki/%E6%B5%85..."""
    lang, title = wiki.split(":", 1)
    return (f"https://{lang}.wikipedia.org/wiki/"
            + urllib.parse.quote(title.strip().replace(" ", "_"), safe="()_,'-"))


def backfill_urls(spots: list[dict]) -> int:
    n = 0
    for s in spots:
        if s.get("desc_source") == "Wikipedia" and s.get("wiki") and not s.get("desc_url"):
            s["desc_url"] = article_url(s["wiki"])
            n += 1
    return n


class _LeadParagraph(HTMLParser):
    """Text of the first non-empty top-level <p> of an article's HTML, and
    whether the page is a disambiguation page."""

    SKIP = {"style", "script", "sup"}
    BOXES = {"table", "figure"}  # an infobox has <p>s of its own (captions, coordinates)

    def __init__(self) -> None:
        super().__init__()
        self.text = ""
        self.disambiguation = False
        self._in_p = False
        self._skip = 0
        self._box = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id") == "disambigbox" or "disambig" in (attrs.get("class") or "").split():
            self.disambiguation = True
        if tag in self.BOXES:
            self._box += 1
        if tag == "p" and not self._box and not self.text and "mw-empty-elt" not in (attrs.get("class") or ""):
            self._in_p, self._buf = True, []
        elif self._in_p and tag in self.SKIP:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in self.BOXES and self._box:
            self._box -= 1
        if self._in_p and tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "p" and self._in_p:
            self._in_p = False
            text = "".join(self._buf).strip()
            if text and not self.text:
                self.text = text

    def handle_data(self, data):
        if self._in_p and not self._skip:
            self._buf.append(data)


def lead_from_html(html: str) -> str:
    """The article's lead paragraph as plain text ("" for disambiguation)."""
    parser = _LeadParagraph()
    parser.feed(html)
    return "" if parser.disambiguation else clean_summary(parser.text)


MATCH_M = {"park": 800}  # a park's points can be far apart
MATCH_M_DEFAULT = 400
MATCH_CACHE = ROOT / ".cache-wiki" / "title_match.json"
_GEO = re.compile(r'class="geo">\s*(-?[\d.]+)\s*;\s*(-?[\d.]+)\s*<')


def article_coords(html: str) -> tuple[float, float] | None:
    m = _GEO.search(html)
    return (float(m.group(1)), float(m.group(2))) if m else None


def matches(spot: dict, coords: tuple[float, float] | None, lead: str) -> bool:
    if coords is None or spot["name_ja"] not in lead:
        return False
    d = math.hypot((spot["lat"] - coords[0]) * 111_320,
                   (spot["lon"] - coords[1]) * 111_320 * math.cos(math.radians(coords[0])))
    return d <= MATCH_M.get(spot.get("kind"), MATCH_M_DEFAULT)


def match_candidates(spots: list[dict]) -> list[dict]:
    names = Counter(s["name_ja"] for s in spots)
    return [s for s in spots if s.get("plannable") and not s.get("wiki") and names[s["name_ja"]] == 1
            and not re.search(r"[\s\u3000（(・、;/?#]", s["name_ja"])]


def match_titles(spots: list[dict]) -> dict[str, int]:
    """One article page per candidate name, one request at a time; what was
    read is cached, so a stopped run resumes."""
    cache = json.loads(MATCH_CACHE.read_text(encoding="utf-8")) if MATCH_CACHE.exists() else {}
    stats = Counter()
    for i, s in enumerate(match_candidates(spots)):
        name = s["name_ja"]
        if name not in cache:
            try:
                html = _get_article("ja", name)
                cache[name] = {"coords": article_coords(html), "lead": lead_from_html(html)}
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                cache[name] = {}
            time.sleep(0.3)
            if i % 50 == 0:
                MATCH_CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        page = cache[name]
        stats["asked"] += 1
        stats["articles"] += bool(page)
        if matches(s, page.get("coords"), page.get("lead", "")):
            s.update(wiki=f"ja:{name}", wiki_match="title+coordinates", desc_ja=page["lead"],
                     desc_source="Wikipedia", desc_url=article_url(f"ja:{name}"))
            stats["matched"] += 1
    MATCH_CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    return dict(stats)


def _get_article(lang: str, title: str) -> str:
    # The article page itself: robots.txt allows /wiki/ for every agent but
    # disallows /api/ (the REST summary endpoint used before 2026-12-15).
    req = urllib.request.Request(article_url(f"{lang}:{title}"),
                                 headers={"User-Agent": "travel-agent-demo/0.3 (python urllib)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def fetch_summary(lang: str, title: str) -> str:
    return lead_from_html(_get_article(lang, title))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--backfill-urls", action="store_true",
                    help="only add desc_url to spots that already have a Wikipedia description")
    ap.add_argument("--clean", action="store_true",
                    help="only re-clean the stored Wikipedia descriptions (no network)")
    ap.add_argument("--source", help="only fetch for spots whose `source` is this (e.g. newly added ones)")
    ap.add_argument("--match-titles", action="store_true",
                    help="link spots without an OSM wikipedia tag to the article of the same name and place")
    args = ap.parse_args()
    spots = json.loads(EXT.read_text(encoding="utf-8"))
    if args.match_titles:
        print(match_titles(spots))
        EXT.write_text(json.dumps(spots, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return
    if args.clean:
        stats = clean_stored(spots)
        EXT.write_text(json.dumps(spots, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(stats)
        return
    if args.backfill_urls:
        n = backfill_urls(spots)
        EXT.write_text(json.dumps(spots, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"desc_url added: {n}")
        return
    todo = [s for s in spots if s.get("wiki") and ":" in s["wiki"]
            and not s.get(FIELD.get(s["wiki"].split(":", 1)[0], ""), "")
            and (args.source is None or s.get("source") == args.source)]
    print(f"spots with a wikipedia link and no description yet: {len(todo)}")
    done = failed = 0
    for s in todo:
        lang, title = s["wiki"].split(":", 1)
        field = FIELD.get(lang)
        if not field:
            continue
        try:
            text = fetch_summary(lang, title)
        except Exception as e:  # noqa: BLE001 — report and continue
            print("  fetch failed:", s["name_ja"], e)
            failed += 1
            continue
        if text:
            s[field] = text
            s["desc_source"] = "Wikipedia"
            s["desc_url"] = article_url(s["wiki"])
            done += 1
        time.sleep(0.15)
    EXT.write_text(json.dumps(spots, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"enriched: {done}; failed: {failed}; total spots: {len(spots)}")


if __name__ == "__main__":
    main()
