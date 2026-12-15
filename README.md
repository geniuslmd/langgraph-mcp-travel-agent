# langgraph-mcp-travel-agent

LangGraph + MCP で作る東京旅行アシスタント。チャット型エージェントに加えて、**天気・予算・経路の制約を検証可能な形で解くプランナー**と、**首都圏の鉄道網（94 路線・1,008 駅、国土数値情報から生成）上の経路探索**が核です。思いつきのデモではなく、数字を実測と監査で裏づけることに手を抜いていません。

A Tokyo travel assistant built with LangGraph + MCP: a chat agent, a deterministic constraint-based itinerary planner (weather-aware, budget-enforced), and route search over a greater-Tokyo rail network (94 lines, 1,008 stations; clipped to a bounding box, see below) built from official MLIT open data — with timetable checks in the test suite to keep the numbers honest.

## 構成

```mermaid
flowchart LR
    subgraph MCP servers
        L[live_server.py<br/>get_weather / plan_walk]
        D[local_server.py<br/>search_spots / station_lines<br/>find_rail_route / estimate_budget]
    end
    A[agent.py<br/>LangGraph create_agent] -->|MultiServerMCPClient| L
    A --> D
    P[planner.py<br/>StateGraph + checkpointer] -->|same tools, no LLM decisions| L
    P --> D
    D --> N[(rail_network_full.json<br/>94 lines / 1,008 stations<br/>MLIT N02 open data)]
    W[web/app.py<br/>FastAPI 三言語 UI] --> P
    P --> R[rail_router.py<br/>共有ルーター（プロセス内）]
    D --> R
```

- **travel-live**（`src/live_server.py`）: Open-Meteo の実天気、OSRM の実道路徒歩ルート
- **travel-local**（`src/local_server.py`）: スポットデータ（二層構造: 精選 128 件 + OSM 長尾 20,361 件、下記「スポットデータ」節）、鉄道網上の Dijkstra 経路探索（乗換ペナルティ 5 分、近接駅は徒歩連絡として接続）、予算計算
- **agent.py**: 両サーバーの 6 ツールを束ねるチャットエージェント（Ollama ローカル / OpenAI 互換 API 切替可）
- **planner.py**: StateGraph による一日行程プランナー。天気（降水確率 50% 以上）で屋内スポットに絞り込み、予算超過時は最も高い有料スポットから外して再計画、状態は checkpointer に保存。経路は MCP ツールと同じルーター（`rail_router.py`）をプロセス内で呼びます

## 経路探索のデータと精度

ネットワークは国土交通省「国土数値情報 鉄道データ N02-22」から `tools/build_network.py` で生成しています（駅座標 `data/station_coords.json` も同じスクリプトが出力。同じ入力からはバイト単位で同じファイルが出ます）。

```bash
curl -LO https://nlftp.mlit.go.jp/ksj/gml/data/N02/N02-22/N02-22_GML.zip
unzip N02-22_GML.zip 'UTF-8/*' -d n02-22
python tools/build_network.py --src n02-22/UTF-8
python tools/reassign_spot_stations.py   # 駅座標が変わったら Tier 2 スポットの最寄り駅を再計算
```

**収録範囲**: 東京都全域ではなく「首都圏の矩形範囲」（経度 138.85–139.98、緯度 35.45–35.95）で切り出した 94 路線・1,008 駅です。範囲外へ伸びる路線は境界で切れます（例: 京成成田空港線は京成高砂–東松戸のみ、横浜市営地下鉄ブルーラインは高島町まで、北は大宮付近まで）。新幹線と、運休・廃止済みの上野動物園モノレール（都営上野懸垂線）は除外。範囲の切断で本体から孤立した断片（東武越生線の 5 駅）は除去しており、残る全駅間に経路があります（テストで検証）。元データが 2022 年版のため、それ以降の開業区間は含みません。

- 区間ジオメトリを連結して駅間エッジを復元（断片化したジオメトリの端点を駅に吸着させる方式では中央線 新宿–中野のような区間が消えるため、軌道への射影吸着を採用）
- 同名異駅の分離: 0.4 km を超えて離れた同名駅は別ノード（単連結クラスタ）。千代田線の赤坂と富士急行線の赤坂のような遠隔の同名駅に加え、つくばエクスプレスの浅草（銀座線・都営浅草線・東武の浅草から約 600 m）や都電の早稲田も別駅として扱い、1 km 以内なら徒歩連絡で結びます。新宿・池袋・大手町のような大きな乗換駅は一体のまま
- 駅名が異なる同一乗換拠点（浜松町／モノレール浜松町）は 0.45 km 以内の徒歩連絡エッジで接続
- 所要時間: 時刻表照合済みの監査値は山手線・銀座線・丸ノ内線・半蔵門線・都営浅草線の全駅間と、日比谷線・中央線・総武線・東海道線・東北線・ゆりかもめの一部区間。それ以外はカテゴリ別（地下鉄/JR/私鉄/AGT/路面）の「停車時分＋距離×傾き」モデル（各駅停車基準）

**精度の確認**: 時刻表の公表値と比べる回帰テストを 7 OD ペアで組込済み（`tests/test_agent.py::test_rail_route_accuracy_audit`、許容幅つき）。現在の計算値は新宿→東京 14 分、池袋→東京 15 分、渋谷→浅草 30 分、上野→浅草 7 分、新宿→三鷹 20 分、渋谷→吉祥寺 23 分、新宿→調布 26 分。監査値のない路線は各駅停車の推定なので、快速・急行の所要時間より長く出ます（例: 大宮→赤羽 22 分、浜松町→羽田空港第2ターミナル 26 分）。計算値は時刻表ではなく計画比較用の概算です。

## 評価

`eval/run_eval.py` に評価ハーネスがあります。プランナーのシナリオ評価（Part A: 決定的・全項目機械判定）と、ローカル LLM（Ollama qwen2.5:3b）のツール選択・数値忠実度の実測（Part B）です。`eval/results.md` はスクリプトの出力そのもの（読み方の注記もスクリプトが書きます）。

- **Part A（プランナー）: 12/12**（2026-12-14、経路網の修正後に再実行）。
- **Part B（3B モデル）**: 最後の実行は 2026-12-09 で 6/6（全体 18/18）。実行ごとに揺れがあり、それ以前の完走回は全体 15/18・16/18（ツールを使わず記憶で答えるケース）。2026-12-14 の修正後は Ollama のない環境のため**再実行していません**。また当時の B1 の正解値（新宿→浅草「23 分・大江戸線」）は浅草の駅統合バグによるもので、現在の正解は 24.5 分（大江戸線＋都営浅草線）。正解値は実行時にルーターから取るように変更済みです。

## Web UI

```bash
uvicorn web.app:app --host 0.0.0.0 --port 8077
```

モバイル優先の三言語 UI（日本語デフォルト／中文／English、切替は Cookie に保存）。デザインは Tailwind CSS + daisyUI で構築し、CSS はローカルでコンパイルして同梱します（CDN 依存なし）。言語ごとに UI 文言・タグ・スポット名と紹介文まで一貫して切り替わります。出発駅・興味タグ・予算・人数・出発時刻から、開場時間を守る時刻表つき一日行程を生成。駅間の経路検索も備えます。

| ホーム（日本語） | 行程結果（中文） |
|---|---|
| ![home](docs/ui4-home-ja.png) | ![plan](docs/ui4-plan-zh.png) |

**性能メモ**: 初版の Web 経由プランは 1 回 188 秒かかっていました。原因は貪欲な順序付けが候補ごとに MCP セッション経由で経路を引いていたためで、ルーターをプロセス内共有モジュール（`rail_router.py`、経路はメモ化）に切り出した結果、MCP 経由のプラン 1 回が **4〜7 秒**（2026-12-14、WSL2 上で天気固定の 3 回実測）まで短縮。グラフ構築は約 0.8〜1 秒で、Web アプリは起動時にワーカースレッドで済ませます。経路計算（Dijkstra）もワーカースレッドで実行し、イベントループを塞ぎません。MCP ツール側も同じルーターのコードを使います（MCP サーバーのプロセス内で同じキャッシュ方式）。

**入力の扱い**: 出発時刻は HH:MM、駅は路線網にあるものだけを受け付け、人数・スポット上限・予算はサーバー側で 1–9 / 1–6 / 0–1,000,000 に丸めます。不正な入力は 500 ではなく各言語のエラーページ（400）。HTML に差し込む値はユーザー入力もデータ由来の文字列（OSM・Wikipedia の名称や紹介文を含む）もすべてエスケープし、スクリプトを一切許可しない CSP ヘッダーを付けています。

## 使い方

```bash
pip install -r requirements-dev.txt   # Render・CI と同じ固定バージョン（または pip install -e ".[dev]"）

# 実ツール確認（LLM 不要）
python src/agent.py --demo

# プランナー（LLM 不要・決定的）
python src/planner.py --start 上野 --tags 艺术,历史 --budget 1500
python src/planner.py --start 新宿 --tags 自然,艺术 --assume-rain

# チャット（ローカル LLM）
ollama pull qwen2.5:3b-instruct
python src/agent.py --ollama "新宿から浅草まで電車でどう行けばいい？"

# チャット（OpenAI 互換 API、要環境変数 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）
python src/agent.py --hosted "東京の明日の天気は？"

# テスト（live は実サービスを叩くため CI では除外）
pytest -q -m "not live"
```

## 運賃計算

運賃は各事業者の公開運賃表（距離段別）を `data/fare_tables.json` に転記し、経路の区間キロ数から引く方式です。対応済み（17 事業者）: JR東日本（2026 年 3 月 14 日改定後の幹線表）、東京メトロ、都営地下鉄（4 路線のみ。都電・舎人ライナーは対象外として未定価を返す）、京王、西武（2026 年 3 月改定表）、東急（世田谷線・こどもの国線は均一運賃として処理）、小田急、京急（特定運賃と空港線加算運賃も実装）、相鉄、東武、京成（成田空港線・千原線は別表のため未定価）、松戸線（旧新京成）、ゆりかもめ、りんかい線、東京モノレール（0.5km 刻みの区間制にそのまま対応）、TX（2026 年 3 月改定表）、横浜市営地下鉄（収録範囲は高島町以北。センター北→新横浜 272 円をテストに組込。以前ここに「路網データ側でブルーラインの駅が欠けている」と書いていましたが、実際の原因は生成スクリプトで 3 号線と 4 号線の表示名が衝突しグリーンラインがブルーラインを上書きしていたことで、修正済み）。運賃表のない 8 事業者（北総鉄道、埼玉新都市交通、埼玉高速鉄道、多摩都市モノレール、富士山麓電気鉄道、横浜高速鉄道、流鉄、舞浜リゾートライン）は未定価です。小田急も較正係数で対応しています（当初アンカー距離を取り違えて『較正不可能』と記録しましたが、公式キロ程で検証し直して訂正済み。経緯は `data/fare_tables.json` に記録）。メトロ⇔都営地下鉄の乗継割引 70 円は、両者を直接乗り継ぐ場合（間に挟まるのは駅間の徒歩連絡のみ）に限って適用します（三田線→JR→南北線のように間に他社線が入る経路には適用しない）。同一事業者の連続区間は通算距離で計算しますが、均一運賃の線（世田谷線など）と運賃表の対象外の線（都電荒川線、京成成田空港線など）は合算せず線ごとに扱うので、対象外の線は常に「未定価」として残ります。

正直な前提を 2 つ書いておきます。

- キロ数はジオメトリ由来で営業キロより系統的に短い（JR 実測 0.86〜0.92 倍、地下鉄 0.75〜0.83 倍）。事業者ごとの較正係数（JR ×1.13、地下鉄 ×1.25 など。`src/fares.py` の `GEOMETRY_CALIBRATION`）を掛け、中央線 東京–新宿の 4 区間だけは営業キロで上書きしています（`data/edge_km_overrides.json`）。検証は報道・公式で確認できる区間運賃との照合です（立川→新宿 IC 528 円、立川→東京 715 円、銀座線 浅草→渋谷 252 円、都営浅草→押上 178 円など、テストに組込済み）。
- 表のない事業者・線区は推測で埋めず「未定価」と返します（`unpriced_legs` に列挙）。時刻つきプラン（`build_timed_plan`）は入場料合計と交通費を分けて出力し（Web UI は現状、入場料のみ表示）、予算判定は入場料だけで行います（運賃のカバーが部分的なため、カバー率の違う金額を混ぜると判定が区間ごとに歪む）。

## スポットデータ（二層構造）

- **Tier 1（精選 128 件）**: `data/spots.json`。入場料・開場時間・日中英の紹介文まで手元で確認した中核データ。
- **Tier 2（OSM 長尾 20,361 件）**: `data/spots_extended.json`。OpenStreetMap から生成した大規模カタログ（博物館・神社仏閣・公園・史跡・展望など）。Geofabrik の関東エクスポートを `tools/build_spots_pbf.py` が osmium で解析し、最寄り駅（1.5 km 以内）へ割当て。Overpass API が混雑で使えない日は `tools/build_spots_osm.py` が代替経路。

品質ゲート（2026-12-08）: 抜き取り確認で「電柱」などの非観光ノイズが混入していたため、`tourism=artwork` は Wikidata/Wikipedia 付きのものだけ残し（975 件→21 件）、インフラ名を除外し、同名 500 m 以内を重複排除。この時点で 1,093 件を除去、残り 20,680 件。その後 2026-12-14 に駅座標の誤り（約 90 駅が全国の同名駅の平均座標になっていた）を直して `tools/reassign_spot_stations.py` で最寄り駅を再割当てし、1.5 km 以内に駅がなくなった 39 件を除外して 20,641 件。

整理（2026-12-15、`tools/curate_tier2.py`）: 有料施設の中にある地物（動物園の展示動物、ディズニーのアトラクション、博物館の展示物など 280 件）を OSM の施設ポリゴンで判定して除去し、20,361 件。Tier 2 の `cost_jpy` と `hours` はすべて `null`（OSM は料金も開場時間も信頼できる形で持たないため、「無料・終日開放」とは書かない）。各スポットに OSM 上の種別 `kind` を付け、時刻つきプランに入れてよいもの（`plannable`）は **神社・寺の境内と、OSM の輪郭で 1 ha 以上・`fee` タグなし・児童遊園や運動場や有料庭園の名前でない公園**に限定（6,287 件）。展望スポットは有料の展望台（サンシャイン 60 など）と区別できないため対象外。プランでは 9:00–17:00 開放と仮定し、料金・時間は「未確認」と表示します。うち 2,287 件は Wikipedia 記事冒頭の要約を紹介文に持ちます（記事 URL つき、`DATA_LICENSE.md`）。

カバー率（`python tools/reassign_spot_stations.py --report` で再計算）: 全 1,008 駅のうち **984 駅に 1.5 km 以内の Tier 2 スポットがあり、737 駅は Tier 2 だけで 10 件以上**（Tier 1 も数えると 984 駅・740 駅）。プランナーの候補は Tier 1 を全件保持し、Tier 2 は `plannable` のうち出発駅に近い 40 件に制限、貪欲選択でも Tier 2 に +15 分相当のハンディを付けて精選スポットを優先します。

## ODPT 連携（進行中）

東京公共交通オープンデータセンター（ODPT）の開発者登録を申請済み（事務局の審査待ち、約 2 営業日）。承認後に時刻表・運行情報・運賃（対応事業者のみ）を接続する計画で、駅 ID マッピング生成スクリプト（`tools/build_odpt_mapping.py`）は準備済み。現時点の所要時間は上記の監査済み推定値であり、時刻表そのものではありません。

## 実測メモ（正直な限界も含む）

- Ollama 3B の実走: 単一タスクの経路質問はツールを正しく呼び数字も忠実だった一方、複合質問（観光＋予算）では予算ツールを使わず暗算して間違えた事例を確認。プランナーはこの弱点を避けるため LLM に判断させない設計です。
- hosted LLM 経路は標準配線のみで、API キーがないため未実測です。
- OSRM デモサーバーの徒歩所要時間は実態と合わない（1.9 km を 3.5 分と返す）ため、距離だけ採用し所要時間は 80 m/分で換算しています。
- 天気 API は共有出口 IP で 429 になったことがあります（時間を置くと回復）。
- httpx は `NO_PROXY` に `[::1]` があると落ちます。さらに絞った値に `127.0.0.1` を入れないと、`ALL_PROXY` の出口プロキシが Ollama（127.0.0.1:11434）への接続を食べて ReadError になります。両モジュールとも import 時点で `localhost,127.0.0.1` に絞っています（この落とし穴は評価ハーネス実行時に実際に踏みました）。

## ライセンス

- **コード**: MIT（`LICENSE`）。
- **データ**: MIT の対象外。詳細と出典表記は [`DATA_LICENSE.md`](DATA_LICENSE.md)。
  - `data/spots_extended.json`: © OpenStreetMap contributors、**ODbL 1.0**（派生データベース）。
    うち Wikipedia 由来の紹介文（`desc_source: "Wikipedia"`）は **CC BY-SA 4.0**、記事 URL を各エントリの `desc_url` に記録。
  - `data/rail_network_full.json` / `data/station_coords.json`: 「国土数値情報（鉄道データ）」（国土交通省）を加工して作成。
  - Web UI は全ページに上記の出典を表示し、Wikipedia 由来の紹介文には記事へのリンクを付けています。

Code is MIT; the OSM-derived spot database is ODbL, Wikipedia-derived
descriptions are CC BY-SA 4.0 with per-entry article links, and the rail
network is processed from MLIT open data — see `DATA_LICENSE.md`.
