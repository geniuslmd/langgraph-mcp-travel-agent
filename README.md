# langgraph-mcp-travel-agent

東京の日帰り旅行プランナー。LangGraph の決定的なプランナー（天気・予算・開場時間の制約）、首都圏の鉄道網（97 路線・1,008 駅、国土数値情報から生成）上の経路と運賃の計算、そして 2 つの MCP サーバーを使うチャットエージェントからなります。

A Tokyo day-trip planner: a deterministic LangGraph planner (weather, budget and opening-hour constraints), route and fare computation over a greater-Tokyo rail network (97 lines, 1,008 stations; clipped to a bounding box, see below) built from MLIT open data, and a chat agent that uses two MCP servers.

## 構成

```mermaid
flowchart LR
    subgraph MCP servers
        L[live_server.py<br/>get_weather / plan_walk]
        D[local_server.py<br/>search_spots / station_lines<br/>find_rail_route / estimate_budget<br/>plan_day]
    end
    A[agent.py<br/>LangGraph create_agent] -->|MultiServerMCPClient| L
    A --> D
    W[travel_agent.web.app<br/>FastAPI + Jinja2 三言語 UI] --> P[planner.py<br/>StateGraph]
    P --> R[rail_router.py + fares.py]
    P --> S[spots.py]
    P -->|CachedWeather| L
    D --> R
    D --> S
    R --> N[(rail_network_full.json<br/>97 lines / 1,008 stations<br/>MLIT N02)]
```

コードは `src/travel_agent/` パッケージにあります。

- **チャットエージェント**（`agent.py`）: 2 つの MCP サーバーの 7 ツールを stdio 経由で使います（Ollama ローカル / OpenAI 互換 API）。MCP はこのエージェントとツールの境界です。
- **プランナー**（`planner.py`）: LangGraph の StateGraph。LLM は使わず、同じ入力には同じ行程を返します。MCP ツール `plan_day` としても公開しており、エージェントは Web UI と同じプランを受け取ります。
- **Web UI**（`web/app.py`、テンプレートは `web/templates/`）: プランナー・ルーター・スポットカタログをプロセス内で呼びます（MCP サブプロセスは起動しない）。天気だけは `live_server` の Open-Meteo 取得を 1 時間キャッシュ・3 秒タイムアウト付きで呼びます。
- **ルーター**（`rail_router.py`）と**運賃**（`fares.py`）は MCP ツール `find_rail_route` と Web UI・プランナーで共有。

## 使い方

```bash
pip install -r requirements-dev.txt && pip install --no-deps -e .   # Render・CI と同じ固定バージョン

python -m travel_agent.planner --start 上野 --tags art,history --budget 1500   # プランナー（LLM 不要）
python -m travel_agent.planner --start 新宿 --tags nature,art --assume-rain --lang en
uvicorn travel_agent.web.app:app --port 8077                                 # Web UI

python -m travel_agent.agent --demo          # MCP ツールを LLM なしで実行
python -m travel_agent.agent --ollama "新宿から浅草まで電車でどう行けばいい？"   # 要 ollama pull qwen2.5:3b-instruct
python -m travel_agent.agent --hosted "東京の明日の天気は？"   # 要 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL

ruff check .
pytest -q -m "not live"                      # live は実サービスを叩くため CI では除外
```

興味タグは言語に依存しない ID（`museum`、`indoor` など、`src/travel_agent/tags.py`）で、日本語・中国語・英語の表示名でも指定できます（`博物館`、`Museum`）。

## プランナーが守ること

```
fetch_weather -> select_candidates -> order_route -> budget_check -> compose
                                          ^               |
                                          +-- 最も高い有料スポットを外して再計画（予算超過の間）
```

次の性質はコードの構造で成り立つもので、`tests/test_planner.py` と評価 Part A が回帰チェックしています。

- **予算**: 入場料合計（人数分）は予算を超えない。単独で予算を超えるスポットは候補に入れず、合計が超える間は最も高い有料スポットを外して並べ直す。無料スポットは外さない。運賃は表示するが予算判定には含めない（運賃の対応範囲が事業者ごとに違うため）。
- **開場時間**: 各訪問は開場時間内に収まり、開場待ちは 60 分まで。移動時間は経路の所要時間に駅からの徒歩（直線距離 × 1.3、80 m/分）を足したもの。電車の移動は始発（5:00）以降。
- **選び方**: 次のスポットは「（移動 + 開場待ち + 10 分）÷ 知名度の重み」が最小のもの。重みは精選スポット（Tier 1）3、Wikipedia 記事のある OSM スポット 2、それ以外 1。固定の加点ではなく移動時間に比例させているので、有名な場所は近くなら選ばれ、遠ければ地元のよく知られた場所に負けます（八王子＋ハイキングは高尾山、大宮＋公園は王子の飛鳥山ではなく近くの与野公園）。2 か所目以降はこの値が 15 以下のもの（Tier 1 なら約 35 分、Wikipedia ありなら約 20 分、それ以外は約 5 分以内）だけを足し、プランの最良より 2 段下のもの（高尾山のあとの名もない公園）は足しません。足せるものがなければプランは短いまま終わり、時間は空けておきます。
- **天気**: 当日の降水確率が 50% 以上なら、屋内スポットがある限り屋内だけにする。天気が取れなければ「雨なし」と明記して続行する。
- **不明なことを作らない**: OpenStreetMap 由来（Tier 2）のスポットは料金・開場時間が `null`。プランに入れるのは神社・寺の境内と 1 ha 以上の無料の公園だけで、9:00–17:00 開放と仮定したうえで「料金・時間未確認」と表示する。動物園・テーマパーク・博物館などの敷地内の地物はカタログから除いている。

## 経路探索

ネットワークは国土交通省「国土数値情報 鉄道データ N02-22」から `tools/build_network.py` で生成しています（同じ入力からはバイト単位で同じファイルが出ます）。

```bash
curl -LO https://nlftp.mlit.go.jp/ksj/gml/data/N02/N02-22/N02-22_GML.zip
unzip N02-22_GML.zip 'UTF-8/*' -d n02-22
python -m tools.build_network --src n02-22/UTF-8
python -m tools.reassign_spot_stations   # 駅座標が変わったら Tier 2 スポットの最寄り駅を再計算
```

- **収録範囲**: 首都圏の矩形範囲（経度 138.85–139.98、緯度 35.45–35.95）の 97 路線・1,008 駅。範囲外へ伸びる路線は境界で切れます（京成成田空港線は京成高砂–東松戸、ブルーラインは高島町まで、北は大宮付近まで）。新幹線と運休中の上野懸垂線は除外。2022 年版のため、それ以降の開業区間はありません。N02 は正式路線名で分けるため、別の電車が同じ路線に入っている所は分けています（東海道線から横須賀線＝品鶴線、中央線から中央・総武線各駅停車）。また N02 が宇都宮線の線路を通過駅（王子・西日暮里）に結んでいた誤りを外し、上野東京ラインの停車駅（大宮–さいたま新都心–浦和–赤羽–尾久–上野–東京）を別路線にしています（`tools/split_jr_services.py`）。
- **探索**: 一般化コスト（分 + 乗換ペナルティ、徒歩は 1.5 倍）のダイクストラ。直通運転（京急⇄都営浅草線、副都心線⇄東横線など）は乗換に数えず、分岐駅での折り返しは乗換に数えます。乗換コスト 10/4/20 分の 3 通りと、別の事業者に乗り継ぐたびに運賃 1 回分（180 円 ÷ 40 円/分）を足す 1 通りの計 4 通りで探索し、候補（1 km 以内なら徒歩のみも）から「所要時間（乗換 1 回 5 分の余裕込み）+ 乗換 1 回 10 分の負担 + 運賃を 1 分 40 円で換算」が最小のものを採ります（新宿→羽田空港第3ターミナルはりんかい線＋モノレール 869 円ではなく品川で京急 580 円、原宿→表参道は渋谷経由ではなく明治神宮前から千代田線）。徒歩連絡は 1 区間・1 km まで。東京メトロの駅どうしを歩いて乗り継ぐのは、メトロの案内にある乗換（赤坂見附–永田町、日比谷–有楽町など、運賃は通し）だけに限ります（それ以外は運賃が 2 回かかるため。神谷町→麹町は霞ヶ関–桜田門を歩く 356 円ではなく日比谷–有楽町経由の 178 円）。
- **所要時間**: 都営地下鉄 4 路線は都営の平日時刻表（ODPT 公開 API）の駅間平均（`tools/toei_run_times.py`）。照合したところ従来の推定は都営で約 2 割速すぎました（[`docs/run_times.md`](docs/run_times.md)）。山手線・銀座線・丸ノ内線・半蔵門線の全区間と JR の一部区間は時刻表照合値。それ以外は「停車時分 + 距離 × 傾き」の推定に、JR・私鉄で同じ列車に乗り続ける 1 駅間ごとに 0.5 分の速達補正（時刻表照合値の区間と各駅停車のみの路線には付けません）。表示は乗換 1 回につき 5 分の余裕込み。時刻表ではなく比較用の概算です。
- **検証**: 23 の代表的な経路（`tests/test_journeys.py`、Yahoo!乗換案内の最速経路の路線と乗換回数）と 7 区間の時刻表照合（`tests/test_agent.py::test_rail_route_accuracy_audit`）。

## 運賃

**計算方法**: 事業者ごとの距離段別 IC 運賃表（`data/fare_tables.json`、出典は `_meta`）を、区間の営業キロで引きます。営業キロは 1,238 区間のうち 1,083 区間が公式値（`tools/build_official_km.py`）、残りは線形データの距離に事業者別の係数を掛けた推定値。同じ事業者の連続区間は通算距離で 1 運賃。加えて、JR 東日本の特定区間運賃（品川–横浜、新宿–八王子など 10 区間）、京急の特定運賃と空港線加算、東京メトロ・都営地下鉄・JR（大都市近郊区間）の「乗った経路に関わらず最短距離で計算」、東京メトロの改札内外の乗換（赤坂見附–永田町、日比谷–有楽町など）を 1 運賃として扱うこと、メトロ⇔都営の直接乗継 70 円引き、均一運賃の線（世田谷線など）を実装しています。対応済み（17 事業者）。運賃表のない 8 事業者（北総鉄道、埼玉新都市交通、埼玉高速鉄道、多摩都市モノレール、富士山麓電気鉄道、横浜高速鉄道、流鉄、舞浜リゾートライン）と、都電荒川線・京成成田空港線など表の対象外の線は「未定価」と返し、推測しません。 経路結果の `fare.fare_units` には、運賃表を引いた距離（`fare_km`。最短経路で計算する事業者ではその距離）を事業者ごとに出します。乗った線の距離（`legs[].km`）とは別物で、たとえば大宮→東京は上野東京ラインで乗っても JR の運賃計算キロは京浜東北線経由の最短 30.3 km です。

**精度（ブラインド）**: `eval/blind/` の 140 区間。駅一覧から乱数（シード固定）で抽出し、事業者の組み合わせ × 乗換回数の 14 層に 10 区間ずつ、開発用セットとテストに出てくる区間は除外。ルーターの予測はコミット da7399d で凍結してから正解を集めました。公式の正解を取得できたのは都営地下鉄の 19 区間（ODPT の事業者提供データ）で、**ブラインドスコア 18/19**（`eval/blind/score.md`）。残り 121 区間（JR・メトロ・私鉄・複数事業者）は正解が未取得です。JR 東日本と東京メトロのサイトは自動取得を拒否し、メトロの ODPT データには開発者キーが要るためです。この 121 区間は `eval/blind/manual_lookup.csv` に並べてあり、事業者の公式ページで手で調べて記入すれば `python eval/blind_manual.py score` が層別に採点します（手順は [`eval/blind/README.md`](eval/blind/README.md)、目標 60 区間以上）。

**開発用セット（回帰用、ホールドアウトではない）**: Yahoo!乗換案内で 2026-12-14 に調べた 70 区間（`eval/reference/journeys.json`）。運賃モデルの変更をこのセットで採点しながら進めたので、数字は開発時の値です。ルーター自身の経路で **68/70 が 1 円単位で一致**（JR のみの経路は 20/22）。偏りがあり、62 区間が乗換なし、14 区間が新宿発です。`python eval/fare_accuracy.py` が `eval/fare_accuracy.md` に全件を書き出します。

**既知の限界**:
- 開発用セットの外れ 2 件はどちらも経路の違いで、運賃はそれぞれの経路で正しい値: 渋谷→横浜は当方が東急東横線（309 円）、参照が JR（440 円）。中野→西船橋は当方が東京メトロ東西線の直通（324 円）、参照が JR 中央線快速＋総武線（616 円）。後者は運賃を経路選びに入れた（2026-12-15）ことで安い直通を選ぶようになったためです。
- 公式キロのない 155 区間は推定距離なので、段の境界近くでは 1 段ずれることがあります。
- 特定区間運賃の金額は第三者の運賃表から転記したもので、JR 東日本の公式資料とはまだ照合できていません（公式サイトが自動取得を拒否）。
- 八高線（地方交通線）も幹線の表で計算しています。

開発用セットでの経緯（50/70 → 64/70 → 68/70 → 69/70 → 68/70）、事業者別の出典、過去の誤りと訂正は [`docs/fares.md`](docs/fares.md) にあります。

## スポットデータ（二層構造）

- **Tier 1（精選 127 件）**: `data/spots.json`。入場料・開場時間・日中英の紹介文を持つ手作りのデータ。2026-12-15 に各スポットの公式サイトで確認した結果を `verified` に記録しています: **料金と時間を確認 48 件**、時間のみ確認 10 件（神社・寺の境内や商業施設で、公式サイトに料金の記載がないもの）、料金のみ 2 件、**未確認 67 件**（`"verified": "no"`。商店街・公園・街歩きなど今回確認しなかった 58 件と、公式サイトが読めなかったか記載がなかった 9 件）。確認したものは `verified_at` と `source`（公式ページの URL）を持ち、ページの記載は `data/tier1_verification.json` に残しています（`tools/apply_tier1_verification.py`）。定休日（`closed_days`）、季節や曜日で変わる時間（`hours_by_month`・`hours_by_day`）、休館期間、最終入場、時間帯で変わる料金もプランに反映し、日付はリクエストの `date`（既定は東京の今日）で決まります。祝日は扱っていません。展覧会ごとに料金が変わる美術館（国立新美術館・東京都美術館など）は料金を「展覧会ごと」とし、入場料合計には 0 円ではなく「料金未定 n 件」として別に示し、無料だけの予算（0 円）では候補にしません。日付で料金が変わる所は幅で示し予算は高い方で数え（サンシャイン水族館 2,600–3,200 円）、東京スカイツリーは当日窓口の料金（2,300 円から。オンライン事前購入は 500 円安い）を使います。予約制（ジブリ美術館など）は注記します。
- **Tier 2（OSM 長尾 20,498 件）**: `data/spots_extended.json`。Geofabrik の関東エクスポートから `tools/build_spots_pbf.py` が生成し（点と線の地物）、複数の区画や穴を持つ公園（OSM のマルチポリゴン・リレーション。大宮公園・新宿中央公園・所沢航空記念公園など）を `tools/add_relation_parks.py` が加え（137 件。位置は輪郭の外接矩形の中心）、最寄り駅（1.5 km 以内）に割り当て、`tools/curate_tier2.py` で整理したもの。

整理の内容: 有料施設の中にある地物（動物園の展示動物、ディズニーのアトラクション、博物館の展示物など 280 件）を OSM の施設ポリゴンで判定して除去。`cost_jpy` と `hours` はすべて `null`（OSM は料金も開場時間も信頼できる形で持たないため）。OSM 上の種別を `kind` に記録し、時刻つきプランに入れてよいもの（`plannable`）は神社・寺の境内（施設の敷地外）と、OSM の輪郭で 1 ha 以上・`fee` タグなし・児童遊園や運動場や有料庭園の名前でない公園に限定し、宗教団体の会館・教会、墓地、複数の社名を並べた地物、精選スポットと同じ場所の重複（宮下公園＝ミヤシタパーク、井の頭恩賜公園（西園）など 19 件）は除外（6,300 件）。展望スポットは有料の展望台と区別できないため対象外。うち 2,315 件は Wikipedia 記事冒頭の要約を紹介文に持ちます（140 字以内で文の切れ目まで、座標表記は除去、曖昧さ回避ページは不採用。記事 URL つき、`DATA_LICENSE.md`）。

カバー率（`python -m tools.reassign_spot_stations --report` で再計算）: 全 1,008 駅のうち **984 駅に 1.5 km 以内の Tier 2 スポットがあり、745 駅は Tier 2 だけで 10 件以上**（Tier 1 も数えると 984 駅・748 駅）。プランナーは Tier 1 の該当スポットを全件、Tier 2 は `plannable` のうち出発駅に近い 40 件を候補にし、Tier 2 には 15 分のハンディを付けて精選スポットを優先します。

MCP の `search_spots` は 1 回に最大 10 件（上限 50）の要約を返します（全件を LLM に渡さない）。

## Web UI

モバイル優先の三言語 UI（日本語／中文／English、Cookie に保存）。Tailwind CSS + daisyUI をローカルでコンパイルして同梱（CDN なし）。

| ホーム（日本語） | 行程結果（中文） |
|---|---|
| ![home](docs/ui4-home-ja.png) | ![plan](docs/ui4-plan-zh.png) |

**応答時間**（`python eval/plan_latency.py` → [`eval/plan_latency.md`](eval/plan_latency.md)、Ryzen 5 7535U / WSL2）: 全 1,008 駅を出発駅に、全タグ・スポット上限 6 で計画した場合、プランナー単体で中央値 0.08 秒・最大 0.39 秒。Web の `POST /plan` の最悪ケースは、ルーターのキャッシュが空で天気 API が応答しない場合の **3.1 秒**（天気の 3 秒タイムアウト + 計画）。起動時にルーターとカタログの構築に約 0.8 秒。

**入力の扱い**: 出発時刻は HH:MM、駅は路線網にあるもの、興味タグはフォームにあるものだけを受け付け、人数・スポット上限・予算はサーバー側で 1–9 / 1–6 / 0–1,000,000 に丸めます。不正な入力や欠けた項目は各言語のエラーページ（400）。リクエスト本文は 8 KB まで（413）、POST は IP ごとに 1 分 20 回まで（429）。HTML に差し込む値はユーザー入力もデータ由来の文字列もすべてエスケープし、スクリプトを一切許可しない CSP を付けています。

## 評価

`eval/run_eval.py` の出力が `eval/results.md` です。

- **Part A（プランナー、LLM なし）: 18/18**。上の「プランナーが守ること」をシナリオごとに確かめるもので、成り立つように作ってあるため、品質の点数ではなく回帰チェックです。
- **Part B（チャットエージェント、Ollama qwen2.5:3b）**: 2026-12-09 の実行では 3 問とも正しいツールを選び数値も合いました（6/6）。ただしその時の経路問題の正解値（新宿→浅草「23 分・大江戸線」）は、のちに直した駅統合のバグによるものでした。それ以前の実行では、ツールを使わず記憶で答える回がありました。それ以降は Ollama のない環境のため実行しておらず、現在の点数としては扱いません。Ollama のあるマシンでの再実行手順は [`eval/PART_B_RERUN.md`](eval/PART_B_RERUN.md)。

## 既知の限界と実測メモ

- 所要時間は都営以外は時刻表ではなく推定。快速・急行は通過駅あたりの一律補正でしか表していません。東京メトロなど他の地下鉄も同じ推定式なので都営と同程度速すぎる可能性が高いですが、時刻表が公開 API にないため未補正です。私鉄の快特（京急の泉岳寺→横浜など）は実際より遅く出ます。
- 運賃は IC 運賃のみ。プランの交通費は表示するだけで予算に含めません。
- Tier 2 スポットの開場時間は仮定（9:00–17:00）です。
- `plan_walk` は FOSSGIS の OSRM 徒歩プロファイル（routing.openstreetmap.de）の距離と所要時間をそのまま返します（浅草寺→東京スカイツリーで 1.7 km・23 分）。利用条件は 1 秒 1 リクエストまで・User-Agent 明示。プランナー本体は外部サービスを使わず、直線距離×1.3 を 80 m/分で換算しています。
- ODPT（公共交通オープンデータ）の時刻表接続は未実装です（駅 ID の対応表を作るスクリプト `tools/build_odpt_mapping.py` のみ）。
- httpx は `NO_PROXY` に `[::1]` があると落ち、絞った値に `127.0.0.1` がないとプロキシが Ollama への接続を奪います。エージェントは import 時に `localhost,127.0.0.1` に絞っています。

## ライセンス

- **コード**: MIT（`LICENSE`）。
- **データ**: MIT の対象外。詳細と出典表記は [`DATA_LICENSE.md`](DATA_LICENSE.md)。
  - `data/spots_extended.json`: © OpenStreetMap contributors、**ODbL 1.0**。うち Wikipedia 由来の紹介文は **CC BY-SA 4.0**（記事 URL を `desc_url` に記録）。
  - `data/rail_network_full.json` / `data/station_coords.json`: 「国土数値情報（鉄道データ）」（国土交通省）を加工して作成。
  - Web UI は全ページに出典を表示し、Wikipedia 由来の紹介文には記事へのリンクを付けています。

Code is MIT; the OSM-derived spot database is ODbL, Wikipedia-derived
descriptions are CC BY-SA 4.0 with per-entry article links, and the rail
network is processed from MLIT open data — see `DATA_LICENSE.md`.
