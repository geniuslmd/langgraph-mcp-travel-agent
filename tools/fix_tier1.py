"""Apply source-checked corrections to the curated tier-1 spots.

Each correction names the spot (by its ``name`` key), the fields to set,
and where the new values come from; the script also stamps
``verified_at`` and ``source`` on the entry, so the data says what was
checked and when. Entries listed under REMOVE are dropped with a reason.

Fields the planner understands besides cost_jpy / hours:
- ``last_entry`` ("HH:MM"): a visit must start by then.
- ``cost_jpy_from`` ({"HH:MM": yen}): the admission for visits starting at
  or after that time (time-of-day pricing).
- ``price_note`` ({"ja", "en", "zh"}): what the single figure does not
  say (weekend fares, counter prices ...).

Usage: python -m tools.fix_tier1     (rewrites data/spots.json; idempotent)
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPOTS = ROOT / "data" / "spots.json"
CHECKED = "2026-12-15"

CORRECTIONS: dict[str, dict] = {
    "东京塔": {
        "set": {"cost_jpy": 1500, "hours": "9:00-23:00", "last_entry": "22:30",
                "price_note": {"ja": "メインデッキのみ（トップデッキは別料金）",
                               "en": "Main Deck only (Top Deck extra)",
                               "zh": "仅主展望台（顶层展望台另收费）"}},
        "source": "https://www.tokyotower.co.jp/fee/ (Main Deck, adult)",
    },
    "涩谷SKY": {
        "set": {"cost_jpy": 2700, "cost_jpy_from": {"15:00": 3400}, "hours": "10:00-22:30",
                "last_entry": "21:20",
                "price_note": {"ja": "Web 購入の料金。15 時以降は 3,400 円、当日窓口は 3,000 円／3,700 円",
                               "en": "Online price; 3,400 from 15:00; at the counter 3,000 / 3,700",
                               "zh": "网上购票价；15 点后 3,400 日元，现场窗口 3,000／3,700 日元"}},
        "source": "https://www.gotokyo.org/jp/spot/1749/index.html (updated 2026-04-23)",
    },
    "丰岛园庭之汤": {
        "set": {"cost_jpy": 2520, "hours": "10:00-23:00", "last_entry": "22:00",
                "tags": ["experience", "indoor"],
                "price_note": {"ja": "平日の一般料金。土日祝・特定日は高くなります",
                               "en": "Weekday price; higher on weekends, holidays and special days",
                               "zh": "工作日价格；周末、节假日和特定日更贵"}},
        "source": "https://www.gotokyo.org/jp/spot/590/index.html (updated 2026-02-13)",
    },
    "千驮木指观音": {
        # The old names pointed at a finger-puppet shop that is in 谷中, and
        # the zh name ("finger Kannon") did not exist at all.
        "rename": "千驮木团子坂一带",
        "set": {"name_ja": "千駄木・団子坂周辺", "name_en": "Sendagi & Dangozaka"},
        "source": "name correction; place unchanged",
    },
}

REMOVE: dict[str, str] = {
    "讲谈社野间纪念馆": "closed since 2019-07-15 for rebuilding "
                         "(https://www.city.bunkyo.lg.jp/bunka/kanko/spot/museum/noma.html)",
}


def apply(spots: list[dict]) -> list[dict]:
    out = []
    for s in spots:
        if s["name"] in REMOVE:
            continue
        fix = CORRECTIONS.get(s["name"]) or next(
            (f for f in CORRECTIONS.values() if f.get("rename") == s["name"]), None)
        if fix:
            s = dict(s, **fix["set"])
            if fix.get("rename"):
                s["name"] = fix["rename"]
            s["verified_at"] = CHECKED
            s["source"] = fix["source"]
        out.append(s)
    return out


def main() -> int:
    spots = json.loads(SPOTS.read_text(encoding="utf-8"))
    fixed = apply(spots)
    SPOTS.write_text(json.dumps(fixed, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(spots)} -> {len(fixed)} spots; {sum('verified_at' in s for s in fixed)} carry verified_at")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
