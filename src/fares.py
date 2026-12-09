"""Distance-band fare calculation from published fare tables.

Each operator's fare is looked up from its own distance-band table
(`data/fare_tables.json`) using the route's per-leg track kilometres.
Operators without a verified table contribute no fare — the result says
which legs were priced and which were not, instead of guessing.

Distances are geometry kilometres from MLIT N02 data, not official
営業キロ, so a route near a band boundary can land one band off. JR East
figures use the post-2026-03-14 幹線 table (IC fares); the ticket fare
is the IC fare rounded up to the next 10 yen, per the revised rules.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

_TABLES: dict | None = None


def _load_tables() -> dict:
    global _TABLES
    if _TABLES is None:
        path = Path(__file__).resolve().parent.parent / "data" / "fare_tables.json"
        _TABLES = json.loads(path.read_text(encoding="utf-8"))
    return _TABLES


# Geometry kilometres understate official 営業キロ (simplified N02
# centrelines). Measured ratios: JR East 0.86-0.92 (Chuo/Tokaido), Tokyo
# subways 0.75-0.83 (Ginza 0.80, Marunouchi 0.79, Hibiya 0.75, Asakusa
# 0.79, Tozai 0.83). Legs are scaled by the operator's calibration
# before the band lookup; factors were chosen so press-/officially
# verified anchor fares land in the correct band. Residuals near band
# edges remain possible and are disclosed in the output note.
# Private railways: Keio measured 0.69-0.82 across three official OD
# distances (factor 1.32 fitted so all three press/official anchors land
# in-band); Seibu measured 0.81-0.85 (factor 1.20, anchor Haijima 521).
GEOMETRY_CALIBRATION = {"東日本旅客鉄道": 1.13, "東京地下鉄": 1.25, "東京都": 1.25,
                        "京王電鉄": 1.32, "西武鉄道": 1.20, "東急電鉄": 1.15,
                        "小田急電鉄": 1.21, "京浜急行電鉄": 1.25, "相模鉄道": 1.19,
                        "東武鉄道": 1.25, "京成電鉄": 1.20, "ゆりかもめ": 1.19,
                        "東京臨海高速鉄道": 1.12, "東京モノレール": 1.12,
                        "首都圏新都市鉄道": 1.28, "横浜市": 1.25}
TOEI_SUBWAY_LINES = ("都営浅草線", "都営三田線", "都営新宿線", "都営大江戸線")
METRO_TOEI_DISCOUNT_JPY = 70


def band_fare(operator: str, km: float, line: str = "") -> int | None:
    """IC fare for one operator leg, or None if no verified table."""
    entry = _load_tables().get(operator)
    if not entry:
        return None
    flat = (entry.get("flat_by_line") or {}).get(line)
    if flat is not None:
        return int(flat)
    only = entry.get("lines_only")
    if only and line not in only:
        return None
    km = km * GEOMETRY_CALIBRATION.get(operator, 1.0)
    if entry.get("exact_km"):
        # Fractional band edges (Tokyo Monorail's 0.5 km zones): compare
        # the calibrated distance directly instead of rounding up.
        for limit, fare in entry["bands"]:
            if km <= limit:
                return fare
        return entry["bands"][-1][1]
    dist = math.ceil(km)  # 営業キロ rule: fractions round up
    for limit, fare in entry["bands"]:
        if dist <= limit:
            return fare
    return entry["bands"][-1][1]


def route_fare(legs: list[dict]) -> dict:
    """Price a routed itinerary leg by leg.

    Walking legs cost nothing. Returns the summed IC fare over priced
    legs plus coverage info so callers can label partial results.
    """
    # Through journeys on one operator are charged on the TOTAL distance
    # across that operator's lines, not per line segment — merge directly
    # consecutive same-operator legs before pricing. (Found via Seibu:
    # Shinjuku-line + Haijima-line priced separately gave 646 instead of
    # the correct through fare 521.)
    units: list[dict] = []
    for leg in legs:
        op = leg.get("operator", "")
        if op in ("", "徒歩"):
            units.append({"operator": "", "line": leg.get("line", ""), "km": 0.0})
            continue
        if units and units[-1].get("operator") == op:
            units[-1]["km"] += float(leg.get("km", 0))
            units[-1]["line"] += "+" + leg.get("line", "")
            units[-1]["to"] = leg.get("to", units[-1].get("to", ""))
        else:
            units.append({"operator": op, "line": leg.get("line", ""),
                          "km": float(leg.get("km", 0)),
                          "from": leg.get("from", ""), "to": leg.get("to", "")})
    total = 0
    priced: list[str] = []
    unpriced: list[str] = []
    ops_priced: set[str] = set()
    for leg in units:
        op = leg.get("operator", "")
        if op in ("", "徒歩"):
            continue
        first_line = leg["line"].split("+")[0]
        entry = _load_tables().get(op) or {}
        pair = (entry.get("pair_fares") or {})
        fare = pair.get(f"{leg.get('from', '')}|{leg.get('to', '')}")
        if fare is None:
            fare = pair.get(f"{leg.get('to', '')}|{leg.get('from', '')}")
        if fare is None:
            fare = band_fare(op, float(leg.get("km", 0)), first_line)
        if fare is not None:
            sur = entry.get("airport_surcharge")
            if sur and sur["line_contains"] in leg["line"] and (
                    leg.get("from", "").startswith(sur["station_prefix"])
                    or leg.get("to", "").startswith(sur["station_prefix"])):
                fare += int(sur["amount"])
        if fare is None:
            unpriced.append(leg["line"])
        else:
            total += fare
            priced.append(leg["line"])
            ops_priced.add(op)
    # Official through-ticketing rule: a journey combining Tokyo Metro
    # and Toei subway legs gets JPY 70 off the combined IC fare.
    discount = 0
    if priced and "東京地下鉄" in ops_priced and "東京都" in ops_priced:
        discount = METRO_TOEI_DISCOUNT_JPY
        total -= discount
    return {
        "transfer_discount_jpy": discount,
        "fare_ic_jpy": total if priced else None,
        "priced_legs": priced,
        "unpriced_legs": unpriced,
        "complete": not unpriced,
        "note": ("Fares are distance-band lookups from published tables using "
                 "geometry kilometres, not official station-pair fares; "
                 "unpriced legs are listed, never guessed."),
    }
