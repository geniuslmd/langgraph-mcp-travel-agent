# Data licences and attribution / データのライセンスと出典

The MIT licence in `LICENSE` covers the **source code** of this repository
(and the hand-written project data listed under "Project data" below). It
does **not** cover the third-party data below, which stays under its own
terms. If you redistribute these files, keep the notices.

本リポジトリの MIT ライセンス（`LICENSE`）はソースコード（と下記「プロジェクト独自データ」）
にのみ適用されます。以下の第三者由来データはそれぞれの条件に従います。

## OpenStreetMap — `data/spots_extended.json` (ODbL 1.0)

The tier-2 spot catalogue is derived from OpenStreetMap data (Geofabrik
Kanto extract, built by `tools/build_spots_pbf.py`; Overpass variant
`tools/build_spots_osm.py`; station re-assignment by
`tools/reassign_spot_stations.py`).

- © OpenStreetMap contributors. https://www.openstreetmap.org/copyright
- This file is a derived database and is made available under the
  **Open Database License (ODbL) 1.0**: https://opendatacommons.org/licenses/odbl/1-0/
- If you publicly use an adapted version of this database, you must also
  offer it under the ODbL.
- Changes made here: POIs filtered by category and a quality gate, assigned
  to the nearest station of this project's rail network within 1.5 km,
  de-duplicated, and tagged with this project's tag vocabulary; then
  (`tools/curate_tier2.py`) features inside zoo, theme-park, museum and
  aquarium outlines removed, price and hours set to null, and an OSM
  `kind` and a `plannable` flag added.

The web UI shows the OSM attribution on every page.

## Wikipedia — `desc_*` fields with `"desc_source": "Wikipedia"` (CC BY-SA 4.0)

2,478 entries of `data/spots_extended.json` carry a description taken from
the opening of a Wikipedia article (the article page, `tools/enrich_wiki.py`). That text is © its Wikipedia authors and licensed
under **CC BY-SA 4.0**: https://creativecommons.org/licenses/by-sa/4.0/

- Attribution is per entry: `desc_url` is the article URL (its history
  page lists the authors); `wiki` holds the language edition and title.
- Modifications: coordinate notes are removed, line breaks joined, and the
  summary is shortened to at most 140 characters, at the last full sentence
  or else ending in "…". Disambiguation pages are not used.
- These text fields remain CC BY-SA 4.0 inside the ODbL database; if you
  reuse them, keep the article link and the licence.

The web UI links "Wikipedia (CC BY-SA 4.0)" to the article next to any
such description it shows.

`wiki_langs` (both spot files, `tools/add_fame.py`) is a count taken from the
article pages on 2026-12-15: the number of other language editions with an
article. `wiki_views` (`data/wiki_views.json`) is the number of times people
read the Japanese article from 2025-12-01 to 2026-11-30, all devices, from the
[Wikimedia pageviews API](https://doc.wikimedia.org/generated-data-platform/aqs/analytics-api/reference/page-views.html)
(CC0), fetched 2026-12-15/16. Seven tier-1 positions are also the articles' coordinates (`data/tier1_wiki.json`).

## 国土数値情報（鉄道データ） — `data/rail_network_full.json`, `data/station_coords.json`

「国土数値情報（鉄道データ）」（国土交通省）
（https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-N02-2022.html ，N02-22）を加工して作成

- 利用条件: 国土数値情報ダウンロードサイト コンテンツ利用規約
  （https://nlftp.mlit.go.jp/ksj/other/agreement_01.html ；政府標準利用規約
  第 2.0 版準拠、CC BY 4.0 と互換）。
- 主な加工内容（`tools/build_network.py`）: 首都圏の矩形範囲で切り出し、区間ジオメトリから
  隣接駅と駅間距離を復元、離れた同名駅の分離、駅座標の平均化、所要時間の推定と時刻表照合値
  での上書き、山手線の環状運転の復元。
- 追加の加工: 同じ正式路線名に入っている別の電車の分離（`tools/split_jr_services.py`）。
  都営地下鉄 4 路線の駅間所要時間は、東京都交通局が ODPT（公共交通オープンデータセンター）
  で公開する平日列車時刻表から求めた駅間の平均値に置き換えています（`tools/toei_run_times.py`。
  出典: 東京都交通局「列車時刻表」、公共交通オープンデータセンター経由、CC BY 4.0
  （https://ckan.odpt.org/ のデータセット記載による）。駅間の平均分数に加工して保存しており、
  時刻表そのものは保存していません）。
- これらのファイルは本プロジェクトが加工したものであり、国土交通省が作成したものではありません。

Processed from MLIT's National Land Numerical Information (railway data,
N02-22); the processing is this project's, not the Ministry's. The Toei subway hop minutes are means computed from 東京都交通局's weekday
train timetables (「列車時刻表」, published through the Public Transportation
Open Data Center, CC BY 4.0 per its catalogue at ckan.odpt.org), changed
into per-hop means; only those means are stored.

## Open-Meteo — weather forecasts (CC BY 4.0)

The planner's weather mode and the `get_weather` tool use forecasts from
Open-Meteo (https://open-meteo.com/), licensed under CC BY 4.0. Nothing is
stored; the web UI credits Open-Meteo on every page.

## Project data (MIT, with the code)

- `data/spots.json` — 127 hand-curated tier-1 spots (prices, opening hours,
  descriptions in zh/ja/en written and checked for this project).
- `data/tier1_verification.json` — what each spot's official site said on
  the check date (URL, values, and a short quote of at most a sentence as
  evidence). The values are facts; the quotes remain the sites' own text.
- `data/fare_tables.json` — fare bands transcribed from the operators'
  published fare tables (sources in the file's `_meta`).
- `data/edge_km_official.json` — official 営業キロ per network edge, read by
  `tools/build_official_km.py` from the cumulative-distance column of the
  station tables in Japanese Wikipedia line articles (the article used for
  each line is listed in `_meta.sources`). Only the numbers are taken; no
  article text is copied.
- `eval/reference/journeys.json` — the regression (dev) set: for 70
  station pairs, the IC fare, the services ridden and the transfers of the
  first result of Yahoo!乗換案内, looked up on 2026-12-14. Only these facts
  are kept (the travel times and distances it showed were removed). They
  are not offered under this repository's MIT licence; Yahoo!乗換案内's
  terms govern that service. Four Toei-only rows were re-verified against
  operator data from ODPT (`official_check`); the rest are not yet
  re-verified against official sources.
- `eval/blind/truth.json` — official IC fares for the blind set, one source
  and date per pair (so far Toei fares from ODPT, provided by 東京都交通局,
  used under the ODPT terms of use). Only the fares are stored.
  Fares and distances are facts; the compilation is part of this project.
