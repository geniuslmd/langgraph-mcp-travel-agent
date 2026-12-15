"""Headline numbers quoted in README / tool docstrings must match the data."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NETWORK = json.loads((ROOT / "data" / "rail_network_full.json").read_text(encoding="utf-8"))
EXT = json.loads((ROOT / "data" / "spots_extended.json").read_text(encoding="utf-8"))
TIER1 = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))
README = (ROOT / "README.md").read_text(encoding="utf-8")
FARES = json.loads((ROOT / "data" / "fare_tables.json").read_text(encoding="utf-8"))


def _n(x: int) -> str:
    return f"{x:,}"


def test_network_counts_are_quoted_correctly():
    lines = len(NETWORK)
    stations = len({s for v in NETWORK.values() for s in v["stations"]})
    assert f"{lines} lines, {_n(stations)} stations" in README
    assert f"{lines} 路線・{_n(stations)} 駅" in README
    assert f"{lines} lines / {_n(stations)} stations" in README
    doc = (ROOT / "src" / "travel_agent" / "local_server.py").read_text(encoding="utf-8")
    assert f"({lines} lines, {_n(stations)} stations" in doc
    # No stale figure left behind anywhere in the README.
    assert not re.search(r"\b999 駅|999 stations|1,004 駅", README)


def test_spot_counts_are_quoted_correctly():
    assert f"精選 {len(TIER1)} 件" in README
    assert f"OSM 長尾 {_n(len(EXT))} 件" in README
    wiki = sum(1 for s in EXT if s.get("desc_source") == "Wikipedia")
    assert f"{_n(wiki)} 件は Wikipedia" in README


def test_operator_count_is_quoted_correctly():
    priced = [k for k in FARES if k != "_meta"]
    assert f"対応済み（{len(priced)} 事業者）" in README
    unpriced = {v["operator"] for v in NETWORK.values()} - set(priced)
    assert f"運賃表のない {len(unpriced)} 事業者" in README
    for op in unpriced:
        assert op in README, op


def test_coverage_figures_are_quoted_correctly():
    from tools.reassign_spot_stations import coverage

    c = coverage(EXT, TIER1)
    assert (f"全 {_n(c['network_stations'])} 駅のうち **{c['stations_with_tier2_spot']} 駅に"
            f" 1.5 km 以内の Tier 2 スポットがあり、{c['stations_with_10plus_tier2']} 駅は") in README
    assert f"Tier 1 も数えると {c['stations_with_any_spot']} 駅・{c['stations_with_10plus_any']} 駅" in README


def test_official_km_coverage_is_quoted_correctly():
    meta = json.loads((ROOT / "data" / "edge_km_official.json").read_text(encoding="utf-8"))["_meta"]
    doc = (ROOT / "src" / "travel_agent" / "fares.py").read_text(encoding="utf-8")
    assert f"({_n(meta['edges_official'])} of {_n(meta['edges_total'])} edges)" in doc
    assert f"営業キロは {_n(meta['edges_total'])} 区間のうち {_n(meta['edges_official'])} 区間が公式値" in README
    assert f"公式キロのない {meta['edges_total'] - meta['edges_official']} 区間" in README
    fares_md = (ROOT / "docs" / "fares.md").read_text(encoding="utf-8")
    assert f"for {_n(meta['edges_official'])} of the\nnetwork's {_n(meta['edges_total'])} edges" in fares_md


def test_fare_accuracy_is_quoted_from_the_eval():
    from eval.fare_accuracy import evaluate

    res = evaluate()
    assert f"**{res['hits']}/{res['total']} が 1 円単位で一致**" in README
    assert f"（JR のみの経路は {res['jr_hits']}/{res['jr_total']}）" in README
    report = (ROOT / "eval" / "fare_accuracy.md").read_text(encoding="utf-8")
    assert f"IC fare exact: {res['hits']}/{res['total']}**" in report


def test_part_a_score_is_quoted_from_the_eval():
    from eval import run_eval

    n = sum(len(sc["checks"]) for sc in run_eval.PLANNER_SCENARIOS)
    assert f"**Part A（プランナー、LLM なし）: {n}/{n}**" in README


def test_latency_figures_match_the_measurement():
    report = (ROOT / "eval" / "plan_latency.md").read_text(encoding="utf-8")
    row = next(line for line in report.splitlines() if line.startswith("| all tags"))
    _name, plans, median, _p99, worst = [c.strip() for c in row.strip("|").split("|")]
    assert int(plans) == len({s for v in NETWORK.values() for s in v["stations"]})
    assert f"中央値 {median.split()[0]} 秒・最大 {worst.split()[0]} 秒" in README
    hang = next(line for line in report.splitlines() if "hanging" in line)
    worst_web = float(hang.strip("|").split("|")[-1].strip().split()[0])
    assert f"**{worst_web:.1f} 秒**" in README and worst_web < 10


def test_readme_makes_no_checkpointer_claim():
    # The planner has no checkpointer; the README once said it had.
    assert "checkpointer" not in README.lower()


def test_blind_fare_score_is_quoted_from_the_score_file():
    import re

    score = (ROOT / "eval" / "blind" / "score.md").read_text(encoding="utf-8")
    m = re.search(r"Blind score \(predictions frozen at commit (\w+)\): (\d+)/(\d+)", score)
    assert m, "eval/blind/score.md has no blind score"
    commit, hits, known = m.groups()
    assert f"コミット {commit} で凍結" in README
    assert f"**ブラインドスコア {hits}/{known}**" in README
    pairs = json.loads((ROOT / "eval" / "blind" / "pairs.json").read_text(encoding="utf-8"))
    assert pairs["_meta"]["commit"] == commit and len(pairs["pairs"]) >= 100


def test_tier1_verification_counts_are_quoted_from_the_data():
    from collections import Counter

    spots = json.loads((ROOT / "data" / "spots.json").read_text(encoding="utf-8"))
    n = Counter(s["verified"] for s in spots)
    assert f"**料金と時間を確認 {n['price+hours']} 件**" in README
    assert f"時間のみ確認 {n['hours']} 件" in README
    assert f"料金のみ {n['price']} 件" in README
    assert f"**未確認 {n['no']} 件**" in README
    check = json.loads((ROOT / "data" / "tier1_verification.json").read_text(encoding="utf-8"))["spots"]
    failed = sum(1 for s in spots if s["verified"] == "no" and s["name_ja"] in check)
    assert f"今回確認しなかった {n['no'] - failed} 件と、公式サイトが読めなかったか記載がなかった {failed} 件" in README


def test_plannable_count_is_quoted_from_the_data():
    ext = json.loads((ROOT / "data" / "spots_extended.json").read_text(encoding="utf-8"))
    assert f"（{_n(sum(1 for s in ext if s.get('plannable')))} 件）" in README


def test_tier2_counts_are_quoted_from_the_data():
    ext = json.loads((ROOT / "data" / "spots_extended.json").read_text(encoding="utf-8"))
    assert f"Tier 2（OSM 長尾 {_n(len(ext))} 件）" in README
    assert f"を `tools/add_relation_parks.py` が加え（{_n(sum(1 for s in ext if s.get('osm_relation')))} 件" in README
    wiki = sum(1 for s in ext if s.get("desc_source") == "Wikipedia")
    assert f"うち {_n(wiki)} 件は Wikipedia 記事冒頭の要約" in README
    assert f"大國魂神社など {_n(sum(1 for s in ext if s.get('wiki_match')))} 件" in README


def test_the_ranking_weights_are_quoted_from_the_planner():
    from travel_agent import planner as p

    line = next(x for x in README.splitlines() if x.startswith("- **選び方**"))
    views = {s["name_ja"]: s.get("wiki_views") for s in [*EXT, *TIER1]}
    for text in (f"（Tier 1）が {p.CURATED_VALUE:g}", f"OSM スポットが {p.OSM_VALUE:g}（",
                 f"記事があれば +{p.WIKI_VALUE:g}）",
                 f"対数で最大 +{p.FAME_VALUE:g}。", f"面積（最大 +{p.PARK_AREA_VALUE:g}）",
                 f"{p.REPEAT_DISCOUNT:g} 倍", f"t/{p.TRAVEL_SCALE_MIN:g}", f"待ち × {p.WAIT_WEIGHT:g}",
                 f"1 か所 {p.VISIT_COST:g} 分", f"歩いて {p.WALK_HOP_MAX_MIN} 分以内",
                 f"1 + t/{p.LOCAL_MIN:g} で割り",
                 f"浅草寺 {views['浅草寺']:,}、西新井大師 {views['西新井大師']:,}、松陰神社 {views['松陰神社']:,}"):
        assert text in line, text
    assert p.RETURN_WEIGHT == 1.0  # quoted without a factor


def test_tool_count_is_quoted_from_the_servers():
    import re

    n = sum(len(re.findall(r"^@mcp\.tool\(\)", (ROOT / "src" / "travel_agent" / f).read_text(encoding="utf-8"),
                           re.M)) for f in ("local_server.py", "live_server.py"))
    assert f"2 つの MCP サーバーの {n} ツール" in README


def test_golden_set_scores_are_quoted_from_the_reports():
    dev = (ROOT / "eval" / "plan_golden_dev.md").read_text(encoding="utf-8")
    groups = {g: (int(a), int(b)) for g, a, b in re.findall(r"([\w-]+) (\d+)/(\d+)",
                                                            dev.split("By origin:")[1].split("\n")[0])}
    first = groups.pop("original")
    added = [sum(v[i] for v in groups.values()) for i in (0, 1)]
    assert f"| 7/22 | 18/22 | {first[0]}/{first[1]} |" in README
    assert f"| — | — | {added[0]}/{added[1]} |" in README
    # The held-out set was scored once; the report must stay that run's.
    held = (ROOT / "eval" / "plan_golden_heldout.md").read_text(encoding="utf-8")
    assert "at commit e46a1f0." in held and "**10/10 cases pass**" in held
    assert "易しい 10 件、1 回だけ採点） | 7/10 | 10/10 | 採点しない |" in README


def test_sealed_scores_are_quoted_from_the_stored_run():
    import hashlib

    from eval import plan_sealed_older as older

    sealed = json.loads((ROOT / "eval" / "plan_golden_sealed.json").read_text(encoding="utf-8"))
    assert hashlib.sha256(older.CASES.read_bytes()).hexdigest() == sealed["sha256"]
    now = older.summary(older.frozen_result())
    n = now["total"]
    assert f"**{now['official']}/{n} cases pass**" in older.SEALED_REPORT.read_text(encoding="utf-8")
    assert n == sealed["cases"] == 24
    ranking = (ROOT / "docs" / "ranking.md").read_text(encoding="utf-8")
    assert f"未見の依頼 {n} 件で {now['official']}/{n}" in README
    assert f"数えると {now['file_rule']}/{n} です" in README and f"it is {now['file_rule']}/{n}." in ranking
    assert f"nobody had tuned on: {now['official']} of {n}**" in ranking

    # The older versions: the report of eval/plan_sealed_older.py, whose frozen
    # column must be the official run's.
    rows = {cells[0]: cells[1:] for line in older.OUT.read_text(encoding="utf-8").splitlines()
            if line.startswith("|") and len(cells := line.strip("| ").split(" | ")) == 4}
    assert rows["**passed**"][0] == f"**{now['official']}/{n}**"
    assert all(rows[k][0] == f"{a}/{b}" for k, (a, b) in now["categories"].items())
    labels = {"international": ("海外でも有名", "international"), "japan": ("国内で有名", "famous in Japan"),
              "park_garden": ("公園・庭園", "parks and gardens"), "museum": ("美術館・博物館", "museums"),
              "multi_tag": ("複数の興味", "several tags"),
              "constrained": ("予算・時刻・休館日の条件つき", "budget, time or closing-day constraint")}
    assert set(labels) == set(now["categories"])
    for key, (ja, en) in labels.items():
        cur, a746, a653 = rows[key]
        assert f"| {ja} | {a746} | {a653} | {cur} |" in README, key
        assert f"| {en} | {a746} | {a653} | {cur} |" in ranking, key
    cur, a746, a653 = rows["**passed**"]
    assert f"| **合計** | {a746.strip('*')} | {a653.strip('*')} | {cur} |" in README
    assert f"| **all** | {a746.strip('*')} | {a653.strip('*')} | {cur} |" in ranking
    gained = now["official"] - int(a746.strip("*").split("/")[0])
    assert f"増えたのは差し引き {gained} 件です" in README


def test_cases_lost_since_the_older_versions_are_named():
    from eval import plan_sealed_older as older

    rows = [line.strip("| ").split(" | ") for line in older.OUT.read_text(encoding="utf-8").splitlines()
            if line.startswith("| h2-")]
    lost = [r for r in rows if r[2].startswith("FAIL") and r[3].startswith("pass") and r[4].startswith("pass")]
    assert f"落とす {len(lost)} 件は" in README
    ranking = (ROOT / "docs" / "ranking.md").read_text(encoding="utf-8")
    assert "fail now: " + ", ".join(r[0] for r in lost[:-1]) + f" and {lost[-1][0]}." in ranking
    part_of = json.loads((ROOT / "data" / "tier1_wiki.json").read_text(encoding="utf-8"))["part_of"]
    for r in lost:
        assert any(n in part_of and n in r[3] and n in r[4] for n in ("築地場外市場", "東京都庁展望室")), r


def test_the_known_limits_quote_the_data():
    spots = {s["name_ja"]: s for s in TIER1}
    names = ("東京都庁展望室", "築地場外市場", "渋谷スカイ", "チームラボプラネッツ")
    views = [spots[n]["wiki_views"] for n in names]
    assert "（東京都庁展望室は {:,}、築地場外市場は {:,}）".format(*views[:2]) in README
    assert "（渋谷スカイ {:,}、チームラボプラネッツ {:,}）".format(*views[2:]) in README
    unverified = ("根津美術館", "アクアパーク品川", "サンシャイン水族館")
    assert [spots[n]["verified"] for n in unverified] == ["no", "no", "price"]


def test_the_variant_comparison_is_quoted_from_its_report():
    from travel_agent import planner as p

    rows = re.findall(r"^\| (.+?) \| (\d+) \| (\S+) \| (\d+)/64 \| \d+ \| (.*?) ?\|",
                      (ROOT / "eval" / "plan_variants.md").read_text(encoding="utf-8"), re.M)
    score = {(v, f, m): (int(n), out) for v, f, m, n, out in rows}
    used = score["views+local fame", f"{p.FAME_VALUE:g}", f"{p.LOCAL_MIN:g}"]
    none = [n for (v, _, _), (n, _) in score.items() if v == "none"]
    top = max(score.values())
    assert used[1] == "" and used[0] == max(n for n, out in score.values() if not out)
    assert top[1].startswith("大宮")
    assert (f"変更前の重みは {score['none', '45', '-'][0]} 件、変更前の方式の最良の重みは {max(none)} 件、"
            f"採用案は {used[0]} 件です。最高点の案（{top[0]} 件）") in README


def test_the_licence_file_counts_the_wikipedia_descriptions():
    n = sum(s.get("desc_source") == "Wikipedia" for s in EXT)
    assert f"{n:,} entries of `data/spots_extended.json`" in (ROOT / "DATA_LICENSE.md").read_text(encoding="utf-8")
