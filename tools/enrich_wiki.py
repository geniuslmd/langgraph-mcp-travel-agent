"""Fill tier-2 descriptions from Wikipedia summaries — real text only.

The PBF builder records each spot's OSM `wikipedia` tag (e.g. "ja:浅草寺")
in the `wiki` field. For those spots we fetch the article's REST summary
and store its opening as the description in that language. Spots without a
Wikipedia link keep empty descriptions: nothing is generated, translated,
or paraphrased by a model. Summaries are © their authors, CC BY-SA —
attribution: "Wikipedia" is recorded per spot in `desc_source`.

Usage: python tools/enrich_wiki.py
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "data" / "spots_extended.json"
FIELD = {"ja": "desc_ja", "en": "desc_en", "zh": "desc_zh"}
MAX_CHARS = 140


def fetch_summary(lang: str, title: str) -> str:
    url = (f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/"
           + urllib.parse.quote(title.replace(" ", "_"), safe=""))
    req = urllib.request.Request(url, headers={"User-Agent": "g2-spot-enrich/1.0 (personal project)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    extract = (data.get("extract") or "").strip()
    return extract[:MAX_CHARS]


def main() -> None:
    spots = json.loads(EXT.read_text(encoding="utf-8"))
    todo = [s for s in spots if s.get("wiki") and ":" in s["wiki"]
            and not s.get(FIELD.get(s["wiki"].split(":", 1)[0], ""), "")]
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
            done += 1
        time.sleep(0.15)
    EXT.write_text(json.dumps(spots, ensure_ascii=False), encoding="utf-8")
    print(f"enriched: {done}; failed: {failed}; total spots: {len(spots)}")


if __name__ == "__main__":
    main()
