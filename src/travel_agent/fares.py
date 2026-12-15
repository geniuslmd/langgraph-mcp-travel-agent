"""Distance-band fare calculation from published fare tables.

Each operator's fare is looked up from its own distance-band table
(`data/fare_tables.json`) using the route's per-leg track kilometres.
Operators without a verified table contribute no fare — the result says
which legs were priced and which were not, instead of guessing.

Distances are official 営業キロ where data/edge_km_official.json has the
edge (1,101 of 1,250 edges) and calibrated geometry kilometres elsewhere,
so a leg that falls back to geometry near a band boundary can land one
band off. JR East figures use the post-2026-03-14 幹線 table (IC fares);
the ticket fare is the IC fare rounded up to the next 10 yen, per the
revised rules.

Operator rules beyond the distance bands (sources in the file's _meta):
- JR East 特定区間運賃: fixed, lower fares between named station pairs
  (品川–横浜, 新宿–八王子 ...), applied when a JR journey starts and ends
  at the pair (``pair_fares``, as for Keikyu's specific fares).
- Shortest-distance charging (``fare_on_shortest_route``): Tokyo Metro,
  Toei subway, and JR East inside the Tokyo 大都市近郊区間 charge the
  shortest distance between the two stations, whatever route is ridden;
  the router passes a ``shortest_km`` function that measures it on the
  operator's own lines.
- Tokyo Metro transfers between differently named stations that keep one
  through fare (``through_walks``: 赤坂見附–永田町 inside the gates,
  日比谷–有楽町 and others out of them): the legs either side of the walk
  are one fare unit.
"""

from __future__ import annotations

import functools
import json
import math
from collections.abc import Callable

from travel_agent.paths import DATA_DIR

_TABLES: dict | None = None


def _load_tables() -> dict:
    global _TABLES
    if _TABLES is None:
        path = DATA_DIR / "fare_tables.json"
        _TABLES = json.loads(path.read_text(encoding="utf-8"))
    return _TABLES


# Fallback for edges without official km: geometry kilometres understate
# official 営業キロ (simplified N02 centrelines). Measured ratios: JR East 0.86-0.92 (Chuo/Tokaido), Tokyo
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


def band_fare(operator: str, km: float, line: str = "",
              official_km: float = 0.0) -> int | None:
    """IC fare for one operator leg, or None if no verified table.

    ``km`` is the leg's total distance and ``official_km`` the part of it
    that is already official 営業キロ; only the remainder (geometry
    kilometres) is scaled by the operator's calibration factor.
    """
    entry = _load_tables().get(operator)
    if not entry:
        return None
    flat = (entry.get("flat_by_line") or {}).get(line)
    if flat is not None:
        return int(flat)
    only = entry.get("lines_only")
    if only and line not in only:
        return None
    official_km = min(official_km, km)
    km = official_km + (km - official_km) * GEOMETRY_CALIBRATION.get(operator, 1.0)
    # Each table's top band reaches the operator's longest journey inside
    # the (clipped) network, so a distance past it can only be calibration
    # overshoot (e.g. Hamamatsucho-Haneda T2: 16.0 km x 1.12 > 17.8 km,
    # the whole Monorail line) and takes the top band.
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


RATE_FIT_KM = 40


@functools.cache
def fare_rate(operator: str, line: str) -> tuple[float, float]:
    """(yen to board, yen per km) approximating the operator's fares: the
    least-squares line through its table up to RATE_FIT_KM. Only for the
    route search, which needs a cost per hop; fares shown come from the
    table. An unpriced line costs nothing, as in generalised_cost."""
    if _fare_rule(operator, line) == "none":
        return 0.0, 0.0
    if _fare_rule(operator, line) == "flat":
        return float(band_fare(operator, 1, line) or 0), 0.0
    top = min(RATE_FIT_KM, max(int(_load_tables()[operator]["bands"][-1][0]), 2))
    xs = range(1, top + 1)
    ys = [band_fare(operator, x, line, x) or 0 for x in xs]
    mx, my = sum(xs) / top, sum(ys) / top
    rate = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    return my - rate * mx, rate


def _fare_rule(operator: str, line: str) -> str:
    """How one line is priced: "band" (operator table), "flat", or "none"."""
    entry = _load_tables().get(operator) or {}
    if line in (entry.get("flat_by_line") or {}):
        return "flat"
    only = entry.get("lines_only")
    if not entry or (only and line not in only):
        return "none"
    return "band"


def through_walks(operator: str) -> set[frozenset]:
    """Station pairs joined by a walk that still count as one journey on
    ``operator`` (the walk is not a fare break)."""
    walks = (_load_tables().get(operator) or {}).get("through_walks") or {}
    return {frozenset(pair) for pairs in walks.values() for pair in pairs}


def _fare_km(operator: str, km: float, official_km: float) -> float:
    """Distance as the band lookup sees it (geometry part calibrated)."""
    official_km = min(official_km, km)
    return official_km + (km - official_km) * GEOMETRY_CALIBRATION.get(operator, 1.0)


def route_fare(legs: list[dict],
               shortest_km: Callable[[str, str, str], tuple[float, float] | None] | None = None) -> dict:
    """Price a routed itinerary leg by leg.

    Walking legs cost nothing. Returns the summed IC fare over priced
    legs plus coverage info so callers can label partial results.
    ``shortest_km(operator, a, b)`` -> (km, official km) of the shortest
    path on that operator's lines; used for operators whose table sets
    ``fare_on_shortest_route`` (Tokyo Metro).
    """
    # Through journeys on one operator are charged on the TOTAL distance
    # across that operator's lines, not per line segment — merge directly
    # consecutive same-operator legs before pricing. (Found via Seibu:
    # Shinjuku-line + Haijima-line priced separately gave 646 instead of
    # the correct through fare 521.) Only lines priced by the operator's
    # band table merge: a flat-fare line (Tokyu Setagaya line) or a line
    # outside the table (Toei Arakawa tram, Keisei Narita Airport line) is
    # always its own unit, so its rule is applied to it and not to
    # whichever line happens to come first in the unit.
    units: list[dict] = []
    for leg in legs:
        op = leg.get("operator", "")
        line = leg.get("line", "")
        if op in ("", "徒歩"):
            units.append({"operator": "", "line": line, "km": 0.0, "km_official": 0.0,
                          "rule": "walk", "from": leg.get("from", ""), "to": leg.get("to", "")})
            continue
        rule = _fare_rule(op, line)
        prev = units[-1] if units else None
        # A walk the operator counts as an in-journey transfer is no fare
        # break: drop it and continue the unit before it.
        if (prev and prev["rule"] == "walk" and len(units) >= 2 and rule == "band"
                and units[-2]["operator"] == op and units[-2]["rule"] == "band"
                and frozenset((prev["from"], prev["to"])) in through_walks(op)):
            units.pop()
            prev = units[-1]
        if prev and prev["operator"] == op and rule == "band" and prev["rule"] == "band":
            prev["km"] += float(leg.get("km", 0))
            prev["km_official"] += float(leg.get("km_official", 0))
            prev["line"] += "+" + line
            prev["to"] = leg.get("to", prev.get("to", ""))
        else:
            units.append({"operator": op, "line": line, "rule": rule,
                          "km": float(leg.get("km", 0)),
                          "km_official": float(leg.get("km_official", 0)),
                          "from": leg.get("from", ""), "to": leg.get("to", "")})
    total = 0
    priced: list[str] = []
    unpriced: list[str] = []
    for unit in units:
        op = unit["operator"]
        if unit["rule"] == "walk":
            unit["fare"] = 0
            continue
        entry = _load_tables().get(op) or {}
        fare = None
        if unit["rule"] == "flat":
            fare = int(entry["flat_by_line"][unit["line"]])
        elif unit["rule"] == "band":
            if entry.get("fare_on_shortest_route") and shortest_km is not None:
                short = shortest_km(op, unit.get("from", ""), unit.get("to", ""))
                if short is not None and (_fare_km(op, *short)
                                          < _fare_km(op, unit["km"], unit["km_official"])):
                    unit["km"], unit["km_official"] = short
            pair = entry.get("pair_fares") or {}
            fare = pair.get(f"{unit.get('from', '')}|{unit.get('to', '')}")
            if fare is None:
                fare = pair.get(f"{unit.get('to', '')}|{unit.get('from', '')}")
            if fare is None:
                fare = band_fare(op, unit["km"], unit["line"].split("+")[0],
                                 unit["km_official"])
            sur = entry.get("airport_surcharge")
            if fare is not None and sur and sur["line_contains"] in unit["line"] and (
                    unit.get("from", "").startswith(sur["station_prefix"])
                    or unit.get("to", "").startswith(sur["station_prefix"])):
                fare += int(sur["amount"])
        unit["fare"] = fare
        if unit["rule"] == "band":
            # The distance the band was looked up with: official 営業キロ,
            # calibrated geometry elsewhere, the shortest path where the
            # operator charges that (the band rounds it up to whole km).
            unit["fare_km"] = round(_fare_km(op, unit["km"], unit["km_official"]), 1)
        if fare is None:
            unpriced.append(unit["line"])
        else:
            total += fare
            priced.append(unit["line"])
    # Official through-ticketing rule: transferring between Tokyo Metro and
    # a Toei subway line gets JPY 70 off the combined IC fare. It needs a
    # direct transfer — the two priced units adjacent, at most a station
    # walking link between them — not merely both operators somewhere in
    # the journey (三田線 -> JR -> 南北線 is not a Metro-Toei transfer).
    discount = 0
    for i in range(len(units) - 1):
        a = units[i]
        j = i + 1
        if units[j]["rule"] == "walk" and j + 1 < len(units):
            j += 1
        b = units[j]
        ops = {a["operator"], b["operator"]}
        if (ops == {"東京地下鉄", "東京都"} and a["rule"] == b["rule"] == "band"
                and a["fare"] is not None and b["fare"] is not None):
            discount = METRO_TOEI_DISCOUNT_JPY
            break
    total -= discount
    return {
        "transfer_discount_jpy": discount,
        # Per fare unit: operator, stations, and the km the fare table was
        # read at (may differ from the legs' km: shortest-route charging,
        # calibration of non-official km). Flat and walking units omitted.
        "fare_units": [{"operator": u["operator"], "from": u.get("from", ""), "to": u.get("to", ""),
                        "fare_km": u["fare_km"], "fare_jpy": u["fare"]}
                       for u in units if "fare_km" in u],
        # None only when something needed a price and nothing could be
        # priced; a walk-only or empty journey costs 0.
        "fare_ic_jpy": total if (priced or not unpriced) else None,
        "priced_legs": priced,
        "unpriced_legs": unpriced,
        "complete": not unpriced,
        "note": ("Fares are distance-band lookups from published tables using "
                 "official 営業キロ where known (calibrated track km otherwise), "
                 "plus the published specific fares for JR East and Keikyu station "
                 "pairs and shortest-distance charging for JR East, Tokyo Metro and "
                 "Toei; unpriced legs are listed, never guessed."),
    }
