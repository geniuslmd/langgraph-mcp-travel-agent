"""Apply the official-site check (data/tier1_verification.json) to data/spots.json.

For every tier-1 spot this sets ``verified`` to what an official page
confirmed on the check date:

- "price+hours": admission and opening hours both read on the official page;
- "hours": hours confirmed, but the page states no fee (shrine and temple
  grounds, shopping complexes); the spot keeps cost 0 as before;
- "price": the price only (hours vary by date and are not modelled, or
  the page states the price but its hours could not be read: status
  "price_only" in the record);
- "no": not checked, or the site refused automated access.

Verified values replace ours: price, hours, last entry, weekly closing
days, seasonal and day-of-week hours, and a closure period. Where the price
depends on the exhibition or the date, or a timed reservation is needed,
a localised ``price_note`` says so. Spots checked earlier by
tools/fix_tier1.py keep their own notes and count as "price+hours".
Idempotent.

Usage: python -m tools.apply_tier1_verification
"""
from __future__ import annotations

import json

from travel_agent.paths import DATA_DIR

SPOTS = DATA_DIR / "spots.json"
CHECK = DATA_DIR / "tier1_verification.json"

NOTES = {
    "exhibitions_extra": {"ja": "特別展は別料金", "zh": "特展另收费",
                          "en": "Special exhibitions are charged separately"},
    "building_free": {"ja": "入館は無料、展覧会はそれぞれ有料", "zh": "入馆免费，各展览单独售票",
                      "en": "Free to enter; each exhibition is ticketed"},
    "per_exhibition": {"ja": "料金は展覧会ごとに異なります", "zh": "票价因展览而异",
                       "en": "Price depends on the exhibition"},
    "teien": {"ja": "料金は展覧会ごとに異なります（庭園のみは 200 円）", "zh": "票价因展览而异（仅庭园 200 日元）",
              "en": "Price depends on the exhibition (garden only ¥200)"},
    "price_varies": {"ja": "料金は日付・購入方法で変わります", "zh": "票价随日期和购票方式变化",
                     "en": "Price varies by date and how you buy"},
    "reservation": {"ja": "日時指定の予約制", "zh": "需预约入场时段",
                    "en": "Timed advance reservation required"},
    "walk_up": {"ja": "当日窓口の料金（オンライン事前購入は {extra} 円安く、日付で変動）",
                "zh": "现场购票价格（网上提前购票便宜 {extra} 日元，随日期变动）",
                "en": "Price at the venue on the day (¥{extra} less online in advance; varies by date)"},
    "range": {"ja": "日付により {low:,}–{high:,} 円（予算は高い方で計算）",
              "zh": "随日期 {low:,}–{high:,} 日元（预算按较高者计算）",
              "en": "¥{low:,}–{high:,} depending on the date (the budget counts the higher)"},
    "overnight": {"ja": "翌朝 9:00 まで営業（深夜は追加料金）", "zh": "营业至次日 9:00（深夜另收费）",
                  "en": "Open overnight until 9:00 (late-night surcharge)"},
}
SPOT_NOTES = {
    "東京国立博物館": ["exhibitions_extra"], "国立科学博物館": ["exhibitions_extra"],
    "東京都現代美術館": ["exhibitions_extra"], "江戸東京博物館": ["exhibitions_extra"],
    "国立西洋美術館": ["exhibitions_extra"], "日本科学未来館": ["exhibitions_extra"],
    "国立新美術館": ["building_free"], "東京都美術館": ["building_free"],
    "練馬区立美術館": ["per_exhibition"], "東京都庭園美術館": ["teien"],
    "森美術館": ["per_exhibition", "reservation"], "アーティゾン美術館": ["per_exhibition", "reservation"],
    "三鷹の森ジブリ美術館": ["reservation"], "東京スカイツリー": ["walk_up"],
    "サンシャイン水族館": ["range"], "チームラボプラネッツ": ["price_varies", "reservation"],
    "六本木ヒルズ展望台": ["price_varies"], "すみだ北斎美術館": ["per_exhibition"],
    "東京ドーム天然温泉 Spa LaQua": ["price_varies", "overnight"],
}
# No single admission: the building is free and every exhibition has its own
# price, so the planner must not call the visit free (None = price unknown).
PRICE_PER_EXHIBITION = {"国立新美術館", "東京都美術館", "練馬区立美術館", "東京都庭園美術館"}
# Closure periods stated on the official page (not in the generic fields).
CLOSED_PERIODS = {"日本科学未来館": [["2026-10-01", "2027-04-22"]],
                  "チームラボプラネッツ": [["2027-01-14", "2027-01-14"], ["2027-02-04", "2027-02-04"]],
                  "サンシャイン水族館": [["2027-01-14", "2027-01-14"]]}
# Tag corrections made with this check.
TAGS = {"東京都庭園美術館": ["art_museum", "indoor", "architecture", "garden"],
        # "National garden", with Japanese, formal and landscape gardens (official page); it had no garden tag.
        "新宿御苑": ["park", "garden", "nature", "stroll"]}


def _hours(value: str | None) -> str | None:
    """Overnight hours ("11:00-9:00") end at midnight for a day plan."""
    if not value:
        return value
    start, end = value.split("-")
    to_min = [int(x) for x in end.split(":")]
    from_min = [int(x) for x in start.split(":")]
    return f"{start}-24:00" if to_min < from_min else value


def _notes(s: dict, rec: dict) -> None:
    codes = SPOT_NOTES.get(s["name_ja"], [])
    if not codes:
        return
    values = {"extra": rec.get("walk_up_extra_jpy", 0), "low": rec["cost_jpy"] or 0,
              "high": rec.get("cost_jpy_max") or 0}
    s["price_note"] = {lang: ("。" if lang != "en" else ". ").join(NOTES[c][lang].format(**values) for c in codes)
                       for lang in ("ja", "zh", "en")}


def apply(spots: list[dict], check: dict) -> dict[str, int]:
    stats = {"price+hours": 0, "hours": 0, "price": 0, "no": 0}
    for s in spots:
        name = s["name_ja"]
        rec = check.get(name)
        if rec is not None and rec["status"] == "price_only":
            s["cost_jpy"] = rec["cost_jpy"]
            if rec.get("cost_jpy_max"):
                s["cost_jpy_max"] = rec["cost_jpy_max"]
            if name in CLOSED_PERIODS:
                s["closed_periods"] = CLOSED_PERIODS[name]
            _notes(s, rec)
            s["verified"], s["verified_at"], s["source"] = "price", rec["checked"], rec["url"]
            s["verified_note"] = rec["reason"]
            stats["price"] += 1
            continue
        if rec is None or rec["status"] != "verified":
            if str(s.get("source", "")).startswith("http"):  # checked by tools/fix_tier1.py
                s["verified"] = "price+hours"
            else:
                s["verified"] = "no"
                if rec is not None:
                    s["verified_note"] = rec["reason"] or "official site not readable"
            stats[s["verified"]] += 1
            continue
        price_ok = rec["cost_jpy"] is not None
        hours_ok = bool(rec["hours"] or rec["hours_by_month"])
        if name in PRICE_PER_EXHIBITION:
            s["cost_jpy"] = None
            price_ok = True
        elif price_ok:
            s["cost_jpy"] = rec["cost_jpy"] + rec.get("walk_up_extra_jpy", 0)
        if rec["hours"]:
            s["hours"] = _hours(rec["hours"])
        elif rec["hours_by_month"]:
            month = int(rec["checked"][5:7])
            s["hours"] = next(m["hours"] for m in rec["hours_by_month"] if month in m["months"])
        for key in ("closed_days", "hours_by_day", "hours_by_month"):
            if rec[key]:
                s[key] = rec[key]
            else:
                s.pop(key, None)
        if rec["last_entry"]:
            s["last_entry"] = rec["last_entry"]
        if rec.get("bus"):
            s["bus"] = {k: rec["bus"][k] for k in ("to", "ride_min", "walk_min", "url")}
        if rec["reservation_required"]:
            s["reservation_required"] = True
        if name in CLOSED_PERIODS:
            s["closed_periods"] = CLOSED_PERIODS[name]
        if name in TAGS:
            s["tags"] = TAGS[name]
        _notes(s, rec)
        s["verified"] = "price+hours" if price_ok and hours_ok else ("hours" if hours_ok else "price")
        s["verified_at"] = rec["checked"]
        s["source"] = rec["url"]
        s.pop("verified_note", None)
        stats[s["verified"]] += 1
    return stats


def main() -> int:
    spots = json.loads(SPOTS.read_text(encoding="utf-8"))
    check = json.loads(CHECK.read_text(encoding="utf-8"))["spots"]
    stats = apply(spots, check)
    SPOTS.write_text(json.dumps(spots, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
