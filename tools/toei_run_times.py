"""Set the Toei subway's hop minutes from Toei's own timetables.

Source: Toei's weekday train timetables (odpt:TrainTimetable) from the
public ODPT API (api-public.odpt.org, no key; the dataset 東京都交通局
列車時刻表 is CC BY 4.0 per the ODPT catalogue, ckan.odpt.org). For every pair of consecutive stops,
the timetable minutes are the mean over all weekday local trains of the
minutes from departure here to departure at the next stop (so dwell is
included, as in the model). Only these per-hop means are stored, in
data/rail_network_full.json; the timetables are not.

Before replacing them, the model's minutes (dwell + km at the subway cruise
speed, or an audited value) are compared with the timetable and the result
is written to docs/run_times.md: the Toei hops ran about a fifth too fast,
which is the check of run times against an official source. The other
operators' timetables are not public (JR East, Tokyo Metro and the private
railways need an ODPT key or refuse automated access), so their minutes
stay modelled. Replaced hops are listed in each line's ``timetable_edges``.
Idempotent: a rerun finds nothing to change and leaves the report alone.

Usage:
    python -m tools.toei_run_times              # fetch (5 requests) and apply
    python -m tools.toei_run_times --cache DIR  # keep/reuse the raw JSON in DIR
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import time
import urllib.parse
import urllib.request
from pathlib import Path

from travel_agent.paths import DATA_DIR, ROOT

UA = "travel-agent-demo/0.3 (timetable check; python urllib)"
API = "https://api-public.odpt.org/api/v4/"
LINES = {"Asakusa": "都営浅草線", "Mita": "都営三田線", "Shinjuku": "都営新宿線", "Oedo": "都営大江戸線"}
NETWORK = DATA_DIR / "rail_network_full.json"
OUT = ROOT / "docs" / "run_times.md"


def _get(path: str, params: dict, cache: Path | None, name: str) -> list:
    if cache and (cache / name).exists():
        return json.loads((cache / name).read_text(encoding="utf-8"))
    url = API + path + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=120) as r:
        body = r.read().decode("utf-8")
    time.sleep(2)  # polite
    if cache:
        cache.mkdir(parents=True, exist_ok=True)
        (cache / name).write_text(body, encoding="utf-8")
    return json.loads(body)


def _norm(name: str) -> str:
    return re.sub(r"[〈(（].*?[〉)）]", "", name).replace("ケ", "ヶ").strip()


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def timetable_hops(trains: list, names: dict[str, str]) -> dict[frozenset, float]:
    """Mean minutes between consecutive stops over all local trains, from
    departure to departure (so the dwell is included, as in the model), to
    arrival at a train's last stop."""
    samples: dict[frozenset, list[int]] = {}
    for train in trains:
        if not str(train.get("odpt:trainType", "")).endswith(".Local"):
            continue
        prev = None
        for stop in train["odpt:trainTimetableObject"]:
            station = stop.get("odpt:departureStation") or stop.get("odpt:arrivalStation")
            depart = stop.get("odpt:departureTime") or stop.get("odpt:arrivalTime")
            if prev and station in names and prev[0] in names:
                gap = (_minutes(depart) - prev[1]) % 1440
                samples.setdefault(frozenset((names[prev[0]], names[station])), []).append(gap)
            prev = (station, _minutes(depart))
    return {pair: statistics.mean(v) for pair, v in samples.items()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cache", type=Path, default=None)
    args = ap.parse_args()
    network = json.loads(NETWORK.read_text(encoding="utf-8"))
    stations = _get("odpt:Station", {"odpt:operator": "odpt.Operator:Toei"}, args.cache, "stations.json")
    names = {s["owl:sameAs"]: _norm(s["dc:title"]) for s in stations}
    rows, total_model, total_tt, issued, changed = [], 0.0, 0.0, set(), 0
    for odpt_line, line in LINES.items():
        trains = _get("odpt:TrainTimetable", {"odpt:railway": f"odpt.Railway:Toei.{odpt_line}",
                                              "odpt:calendar": "odpt.Calendar:Weekday"},
                      args.cache, f"{odpt_line}.json")
        issued |= {t.get("dct:issued") for t in trains if t.get("dct:issued")}
        tt = {p: round(m, 1) for p, m in timetable_hops(trains, names).items()}
        spec = network[line]
        model = {frozenset(e[:2]): e[2] for e in spec["edges"]}
        both = [p for p in model if p in tt]
        m, t = sum(model[p] for p in both), sum(tt[p] for p in both)
        worst = max(both, key=lambda p: abs(model[p] - tt[p]))
        rows.append((line, len(model), len(both), m, t, worst, model[worst], tt[worst]))
        total_model, total_tt = total_model + m, total_tt + t
        for e in spec["edges"]:
            pair = frozenset(e[:2])
            if pair in tt and e[2] != tt[pair]:
                e[2] = tt[pair]
                changed += 1
        spec["timetable_edges"] = sorted("|".join(sorted(p)) for p in both)
    if not changed:
        print("Toei hop minutes already match the timetables; nothing to do.")
        return 0
    NETWORK.write_text(json.dumps(network, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    lines = [
        "# Run times: model vs timetable (Toei subway)",
        "",
        "Written by `python -m tools.toei_run_times` when it replaced the Toei hop",
        "minutes with timetable values. Timetable: Toei weekday train timetables",
        f"(ODPT public API, issued {', '.join(sorted(issued))}); per hop, the mean over all",
        "local trains, departure to departure. Model: the hop minutes the network had",
        "before (dwell + km at the subway cruise speed, or an audited value).",
        "",
        "| Line | Hops | Matched | Model min | Timetable min | Model / timetable | Largest gap (min) |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for line, n, k, m, t, worst, wm, wt in rows:
        a, b = sorted(worst)
        lines.append(f"| {line} | {n} | {k} | {m:.0f} | {t:.0f} | {m / t:.2f} | {a}–{b}: {wm:g} vs {wt:g} |")
    lines += [
        "",
        f"All matched hops: model {total_model:.0f} min vs timetable {total_tt:.0f} min "
        f"({total_model / total_tt:.2f}), so the modelled subway minutes run about "
        f"{round((1 - total_model / total_tt) * 100)}% fast.",
        "The Toei hops now use the timetable means. Tokyo Metro and the other",
        "subway-category lines use the same cruise-speed model and are probably",
        "fast by a similar margin, but their timetables are not public (ODPT key",
        "needed), so they are left as modelled. JR and private-railway minutes are",
        "not checked against any timetable.",
        "",
    ]
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"{changed} hops changed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
