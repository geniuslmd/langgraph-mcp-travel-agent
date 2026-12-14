# langgraph-mcp-travel-agent

LangGraph + MCP で作る東京旅行アシスタント。チャット型エージェントに加えて、**天気・予算・経路の制約を検証可能な形で解くプランナー**と、**東京都内のほぼ全路線（95 路線・999 駅）を収録した実データの経路探索**が核です。思いつきのデモではなく、数字を実測と監査で裏づけることに手を抜いていません。

A Tokyo travel assistant built with LangGraph + MCP: a chat agent, a deterministic constraint-based itinerary planner (weather-aware, budget-enforced), and route search over a near-complete Tokyo rail network (95 lines, 999 stations) built from official MLIT open data — with timetable audits to keep the numbers honest.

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
    D --> N[(rail_network_full.json<br/>95 lines / 999 stations<br/>MLIT N02 open data)]
    W[web/app.py<br/>FastAPI 三言語 UI] --> P
    P --> R[rail_router.py<br/>共有ルーター（プロセス内）]
    D --> R
```

- **travel-live**（`src/live_server.py`）: Open-Meteo の実天気、OSRM の実道路徒歩ルート
- **travel-local**（`src/local_server.py`）: スポットデータ（二層構造: 精選 128 件 + OSM 長尾 20,680 件、下記「スポットデータ」節）、全線ネットワーク上の Dijkstra 経路探索（乗換ペナルティ 5 分、近接駅は徒歩連絡として接続）、予算計算
- **agent.py**: 両サーバーの 6 ツールを束ねるチャットエージェント（Ollama ローカル / OpenAI 互換 API 切替可）
- **planner.py**: StateGraph による一日行程プランナー。天気で室内外を切替、予算超過時は最も高い有料スポットから外して再計画、状態は checkpointer に保存

## 経路探索のデータと精度

ネットワークは国土交通省「国土数値情報 鉄道データ N02-22」から `tools/build_network.py` で再現可能に生成しています。

- 区間ジオメトリを連結して駅間エッジを復元（断片化したジオメトリの端点を駅に吸着させる方式では中央線 新宿–中野のような区間が消えるため、軌道への射影吸着を採用）
- 同名異駅の分離（千代田線の赤坂と富士急行線の赤坂が同名接続して幽霊ルートを作ったため、距離クラスタで分離）
- 駅名が異なる同一乗換拠点（浜松町／モノレール浜松町）は 0.45 km 以内の徒歩連絡エッジで接続
- 所要時間: 主要 10 路線＋区間は時刻表照合済みの監査値、それ以外はカテゴリ別（地下鉄/JR/私鉄/AGT）に較正した「停車時分＋距離×傾き」モデル

**精度監査**（2026-12、OD 20 ペアを時刻表の公表値と比較し、回帰テストにも組込済み）: 新宿→東京 14 分、渋谷→浅草 30 分、池袋→東京 15 分、新宿→吉祥寺 17 分、新宿→町田 49 分など、大半が ±15% 以内。既知のばらつき: 大宮→赤羽は長距離駅間の傾きの限界で約 +30%、モノレール経由の羽田空港は約 +35%。計算値は時刻表ではなく計画比較用の概算です。

## 評価

`eval/run_eval.py` に評価ハーネスがあります。プランナーのシナリオ評価（決定的・全項目機械判定）と、ローカル LLM（Ollama qwen2.5:3b）のツール選択・数値忠実度の実測です。最新実測（2026-12-09）は **プランナー 12/12、全体 18/18**。ただし Part B（3B モデル）は実行ごとに揺れがあり、過去の完走回は 15/18・16/18（ツールを使わず記憶で答えるケース）でした。安定しているのは決定的プランナーの 12/12 で、内訳と切り分けは `eval/results.md` に記録しています（モデルが弱い項目は弱いまま書いてあります）。

## Web UI

```bash
uvicorn web.app:app --host 0.0.0.0 --port 8077
```

モバイル優先の三言語 UI（日本語デフォルト／中文／English、切替は Cookie に保存）。デザインは Tailwind CSS + daisyUI で構築し、CSS はローカルでコンパイルして同梱します（CDN 依存なし）。言語ごとに UI 文言・タグ・スポット名と紹介文まで一貫して切り替わります。出発駅・興味タグ・予算・人数・出発時刻から、開場時間を守る時刻表つき一日行程を生成。駅間の経路検索も備えます。

| ホーム（日本語） | 行程結果（中文） |
|---|---|
| ![home](docs/ui4-home-ja.png) | ![plan](docs/ui4-plan-zh.png) |

**性能メモ**: 初版の Web 経由プランは 1 回 188 秒かかっていました。原因は貪欲な順序付けが候補ごとに MCP セッション経由で経路を引いていたためで、ルーターをプロセス内共有モジュール（`rail_router.py`、グラフ構築 0.38 秒・経路はメモ化）に切り出した結果、**実測で約 5 秒**まで短縮。MCP ツール側も同じルーターを共有します。

## 使い方

```bash
pip install -e ".[dev]"

# 実ツール確認（LLM 不要）
python src/agent.py --demo

# プランナー（LLM 不要・決定的）
python src/planner.py --start 上野 --tags 艺术,历史 --budget 1500
python src/planner.py --start 新宿 --tags 自然,艺术 --assume-rain

# チャット（ローカル LLM）
ollama pull qwen2.5:3b-instruct
python src/agent.py --ollama "新宿到浅草坐电车怎么走？"

# チャット（OpenAI 互換 API、要環境変数 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）
python src/agent.py --hosted "东京明天天气怎么样？"

# テスト（live は実サービスを叩くため CI では除外）
pytest -q
```

## 運賃計算

運賃は各事業者の公開運賃表（距離段別）を `data/fare_tables.json` に転記し、経路の区間キロ数から引く方式です。対応済み: JR東日本（2026 年 3 月 14 日改定後の幹線表）、東京メトロ、都営地下鉄（4 路線のみ。都電・舎人ライナーは対象外として未定価を返す）、京王、西武（2026 年 3 月改定表）、東急（世田谷線・こどもの国線は均一運賃として処理）、小田急、京急（特定運賃と空港線加算運賃も実装）、相鉄、東武、京成（成田空港線・千原線は別表のため未定価）、松戸線（旧新京成）、ゆりかもめ、りんかい線、東京モノレール（0.5km 刻みの区間制にそのまま対応）、TX（2026 年 3 月改定表）、横浜市営地下鉄（ただし路網データ側で中川などブルーラインの一部駅が欠けており、市営地下鉄だけの経路は一部成立しません——運賃表自体は検証済みです）。残る未定価は多摩モノレール・埼玉高速鉄道などごく一部です。小田急も較正係数で対応しています（当初アンカー距離を取り違えて『較正不可能』と記録しましたが、公式キロ程で検証し直して訂正済み。経緯は `data/fare_tables.json` に記録）。メトロ⇔都営の乗継割引 70 円も公式ルールどおり実装しています。

正直な前提を 2 つ書いておきます。

- キロ数はジオメトリ由来で営業キロより系統的に短い（JR 実測 0.86〜0.92 倍、地下鉄 0.75〜0.83 倍）。事業者ごとの較正係数（JR ×1.13、地下鉄 ×1.25）を掛け、監査済み区間は営業キロで上書きしています。検証は報道・公式で確認できる区間運賃との照合です（立川→新宿 IC 528 円、立川→東京 715 円、銀座線 浅草→渋谷 252 円、都営浅草→押上 178 円など、テストに組込済み）。
- 表のない事業者（私鉄各社など）は推測で埋めず「未定価」と返します。プランナーは門票合計と交通費を分けて表示し、運賃のカバーが部分的な間は予算判定を門票側だけで行います（カバー率の違う金額を混ぜると判定が区間ごとに歪むため）。

## スポットデータ（二層構造）

- **Tier 1（精選 128 件）**: `data/spots.json`。入場料・開場時間・日中英の紹介文まで手元で確認した中核データ。
- **Tier 2（OSM 長尾 20,680 件）**: `data/spots_extended.json`。OpenStreetMap から生成した大規模カタログ（博物館・神社仏閣・公園・史跡・展望など）。Geofabrik の関東エクスポートを `tools/build_spots_pbf.py` が osmium で解析し、最寄り駅（1.5 km 以内）へ割当て。Overpass API が混雑で使えない日は `tools/build_spots_osm.py` が代替経路。

品質ゲート（2026-12-08）: 抽查で「電柱」などの非観光ノイズが混入していたため、`tourism=artwork` は Wikidata/Wikipedia 付きのものだけ残し（975 件→21 件）、インフラ名を除外し、同名 500 m 以内を重複排除。実測で 1,093 件を除去、残り 20,680 件。

カバー率（実測）: 全 1,004 駅のうち **901 駅に徒歩圏のスポットがあり、711 駅は 10 件以上**。Tier 2 には料金・開場時間を捏造しない: 屋外は常時開放扱い、屋内で時間不明のものは時刻表プランから除外し検索専用にします。プランナーの候補は Tier 1 を全件保持し Tier 2 は最寄り 40 件に制限、経路の貪欲選択でも Tier 2 に +15 分相当のハンディを付けて「駅前の銅像ばかり」にならないようにしています。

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
