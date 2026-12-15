"""Fill blind-set truth from ODPT (公共交通オープンデータセンター) fare data.

ODPT publishes the operators' own station-to-station fares (odpt:RailwayFare).
Toei's are on the public endpoint (no key); Tokyo Metro's and several
private railways' need a free developer key (ODPT_API_KEY). For every
single-operator pair in eval/blind/pairs.json whose operator ODPT covers,
this looks up the IC fare between the two stations and records it in
eval/blind/truth.json with its source and the date it was fetched. Pairs
that already have a truth are left alone. One request per origin station,
two seconds apart.

With ``--dev`` it instead checks the regression (dev) set,
eval/reference/journeys.json: each Toei-only journey gets an
``official_check`` with the ODPT fare and whether it agrees.

Usage:
    python eval/blind_truth_odpt.py                    # Toei (public)
    ODPT_API_KEY=... python eval/blind_truth_odpt.py   # + keyed operators
    python eval/blind_truth_odpt.py --dev
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import time
import urllib.parse
import urllib.request

from travel_agent.paths import ROOT

BLIND = ROOT / "eval" / "blind"
PAIRS = BLIND / "pairs.json"
TRUTH = BLIND / "truth.json"
UA = "travel-agent-demo/0.3 (fare check; python urllib)"
PUBLIC = "https://api-public.odpt.org/api/v4/"
KEYED = "https://api.odpt.org/api/v4/"
# our operator name -> (ODPT operator, public endpoint?)
OPERATORS = {"東京都": ("Toei", True), "東京地下鉄": ("TokyoMetro", False)}
TOEI_SUBWAY = ("Toei.Asakusa", "Toei.Mita", "Toei.Shinjuku", "Toei.Oedo")
TOEI_SUBWAY_LINES = {"都営浅草線", "都営三田線", "都営新宿線", "都営大江戸線"}


def _get(path: str, params: dict, public: bool) -> list:
    if not public:
        params = {**params, "acl:consumerKey": os.environ["ODPT_API_KEY"]}
    url = (PUBLIC if public else KEYED) + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _norm(name: str) -> str:
    return re.sub(r"[〈(（].*?[〉)）]", "", name).replace("ヶ", "ケ").strip()


def station_ids(operator: str, public: bool) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for s in _get("odpt:Station", {"odpt:operator": f"odpt.Operator:{operator}"}, public):
        if operator == "Toei" and not s["owl:sameAs"].removeprefix("odpt.Station:").startswith(TOEI_SUBWAY):
            continue
        out.setdefault(_norm(s["dc:title"]), []).append(s["owl:sameAs"])
    return out


def check_dev_set() -> int:
    path = ROOT / "eval" / "reference" / "journeys.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    ids = station_ids("Toei", True)
    today = dt.date.today().isoformat()
    for j in data["journeys"]:
        if not all(any(s.startswith(line) for line in TOEI_SUBWAY_LINES) for s in j["services"]):
            continue
        time.sleep(2)
        rows = _get("odpt:RailwayFare", {"odpt:fromStation": ids[_norm(j["from"])][0]}, True)
        fares = {r["odpt:toStation"]: r["odpt:icCardFare"] for r in rows}
        fare = next(fares[x] for x in ids[_norm(j["to"])] if x in fares)
        j["official_check"] = {"fare_ic_jpy": fare, "agrees": fare == j["ic_fare_jpy"],
                               "source": f"ODPT odpt:RailwayFare (Toei, operator-provided), fetched {today}"}
        print(j["from"], j["to"], j["ic_fare_jpy"], fare)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dev", action="store_true", help="check the regression (dev) set instead")
    if ap.parse_args().dev:
        return check_dev_set()
    pairs = json.loads(PAIRS.read_text(encoding="utf-8"))["pairs"]
    truth = json.loads(TRUTH.read_text(encoding="utf-8")) if TRUTH.exists() else {"_meta": {}, "pairs": {}}
    today = dt.date.today().isoformat()
    todo: dict[str, list[dict]] = {}
    for p in pairs:
        ops = {leg["operator"] for leg in p["predicted"]["legs"] if leg["operator"] != "徒歩"}
        if p["id"] in truth["pairs"] or len(ops) != 1:
            continue
        (op,) = ops
        rail = [leg for leg in p["predicted"]["legs"] if leg["operator"] != "徒歩"]
        if op == "東京都" and any(leg["line"] not in TOEI_SUBWAY_LINES for leg in rail):
            continue  # tram or liner legs: a separate fare system, looked up by hand
        if op in OPERATORS and (OPERATORS[op][1] or os.environ.get("ODPT_API_KEY")):
            # Walking legs are free: the fare is between the first and last stations ridden.
            todo.setdefault(op, []).append({**p, "rail_from": rail[0]["from"], "rail_to": rail[-1]["to"]})
    for op, ps in todo.items():
        odpt_op, public = OPERATORS[op]
        ids = station_ids(odpt_op, public)
        fares: dict[str, dict[str, int]] = {}
        for p in ps:
            a, b = ids.get(_norm(p["rail_from"])), ids.get(_norm(p["rail_to"]))
            if not a or not b:
                print("  no ODPT station for", p["id"], p["rail_from"], p["rail_to"])
                continue
            if a[0] not in fares:
                time.sleep(2)
                rows = _get("odpt:RailwayFare", {"odpt:fromStation": a[0]}, public)
                fares[a[0]] = {r["odpt:toStation"]: r["odpt:icCardFare"] for r in rows}
            fare = next((fares[a[0]][x] for x in b if x in fares[a[0]]), None)
            if fare is None:
                print("  no ODPT fare for", p["id"], p["from"], p["to"])
                continue
            truth["pairs"][p["id"]] = {
                "fare_ic_jpy": fare,
                "fare_between": [p["rail_from"], p["rail_to"]],
                "source": f"ODPT odpt:RailwayFare ({odpt_op}, operator-provided), fetched {today}",
            }
            print(p["id"], p["rail_from"], p["rail_to"], fare)
    truth["_meta"] = {
        "what": "Official IC fare per blind pair (eval/blind/pairs.json id), with its source and date.",
        "licence": "Only the fare (a fact) and its source are stored. ODPT data is used under the ODPT "
                   "terms of use (https://developer.odpt.org/); the Toei fares are provided by 東京都交通局.",
    }
    TRUTH.write_text(json.dumps(truth, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
