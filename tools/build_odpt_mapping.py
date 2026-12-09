"""Build the ODPT station-ID mapping once an ODPT access token is available.

Fetches odpt:Station for the operators ODPT covers (Tokyo Metro, Toei,
JR East, Yurikamome, TWR Rinkai, Tokyo Monorail, Tama Monorail) and joins
them to our MLIT network by Japanese station name + railway, writing
data/odpt_stations.json: {our_station_name: {odpt_id, railway, operator}}.

Stations that cannot be matched unambiguously are reported, not guessed —
same-name stations on different railways stay separate, mirroring the
network builder's clustering rule.

Usage:
    ODPT_API_KEY=... python tools/build_odpt_mapping.py
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.odpt.org/api/v4/odpt:Station"
OPERATORS = {
    "odpt.Operator:TokyoMetro": "TokyoMetro",
    "odpt.Operator:Toei": "Toei",
    "odpt.Operator:JR-East": "JR-East",
    "odpt.Operator:Yurikamome": "Yurikamome",
    "odpt.Operator:TWR": "TWR",
    "odpt.Operator:TokyoMonorail": "TokyoMonorail",
    "odpt.Operator:TamaMonorail": "TamaMonorail",
}


def fetch(operator: str, key: str) -> list[dict]:
    q = urllib.parse.urlencode({"acl:consumerKey": key, "odpt:operator": operator})
    with urllib.request.urlopen(f"{API}?{q}", timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    key = os.environ.get("ODPT_API_KEY", "")
    if not key:
        print("ODPT_API_KEY not set — nothing to do yet.", file=sys.stderr)
        return 2
    net = json.loads((ROOT / "data" / "rail_network_full.json").read_text(encoding="utf-8"))
    ours: dict[str, set[str]] = {}
    for line, v in net.items():
        for s in v["stations"]:
            ours.setdefault(s, set()).add(line)

    mapping: dict[str, dict] = {}
    ambiguous: list[str] = []
    for op_id, op_name in OPERATORS.items():
        for st in fetch(op_id, key):
            ja = st.get("dc:title") or st.get("odpt:stationTitle", {}).get("ja")
            if not ja or ja not in ours:
                continue
            entry = {
                "odpt_id": st["owl:sameAs"],
                "railway": st.get("odpt:railway", ""),
                "operator": op_name,
            }
            if ja in mapping and mapping[ja]["odpt_id"] != entry["odpt_id"]:
                ambiguous.append(ja)
                continue
            mapping[ja] = entry
    out = ROOT / "data" / "odpt_stations.json"
    out.write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"mapped {len(mapping)} stations -> {out}")
    if ambiguous:
        print(f"ambiguous (skipped, resolve manually): {sorted(set(ambiguous))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
