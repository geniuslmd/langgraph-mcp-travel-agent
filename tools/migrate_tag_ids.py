"""Rewrite the spot catalogues' tags from labels to tag ids (travel_agent.tags).

The data used Chinese labels as tags ("博物馆", "室内"); the ids are
language-neutral and every UI label comes from travel_agent.tags. Idempotent:
ids stay ids. Fails on any tag it does not know rather than guessing.

Usage: python -m tools.migrate_tag_ids
"""
from __future__ import annotations

import json

from travel_agent.paths import DATA_DIR
from travel_agent.tags import normalize


def migrate(spots: list[dict]) -> list[dict]:
    out = []
    for s in spots:
        ids = [normalize(t) for t in s["tags"]]
        if None in ids:
            raise SystemExit(f"unknown tag in {s['name']}: {s['tags']}")
        out.append(dict(s, tags=ids))
    return out


def main() -> int:
    for name, dump in (("spots.json", {"indent": 1}),
                       ("spots_extended.json", {"separators": (",", ":")})):
        path = DATA_DIR / name
        spots = migrate(json.loads(path.read_text(encoding="utf-8")))
        path.write_text(json.dumps(spots, ensure_ascii=False, **dump), encoding="utf-8")
        print(name, len(spots))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
