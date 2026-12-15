# Fares: method, sources and history

The README has the short version (how fares are computed, the measured
accuracy, the known limits). This file keeps the details and how the fare
model got to where it is, so that the README does not have to.

## Sources per operator

All tables are IC-card fares by distance band, transcribed into
`data/fare_tables.json`; `_meta` there records the source of each.

| Operator | Table | Notes |
|---|---|---|
| JR East | 幹線, post-2026-03-14 | The revision merged 電車特定区間 and 山手線内 into 幹線. Ticket fare = IC fare rounded up to 10 yen. 八高線 is 地方交通線 (its 7–10 km band is 220, not 209) but is priced with 幹線. |
| JR East 特定区間 | 10 station pairs | Kept by the 2026 revision against competing private lines (東京–西船橋, 新宿–八王子/高尾/拝島, 渋谷–吉祥寺/横浜, 品川–横浜, and three pairs to 逗子, which is outside the network). The figures come from a third-party table (時刻表の達人); JR East's own pages refused automated access, so they have not been checked against a JR East document. |
| Tokyo Metro | 5 bands | Charged on the shortest distance between the two stations, whatever route is ridden (営業のご案内, 2026-03-14). |
| Toei subway | 6 bands | The four subway lines only. 都電荒川線 and 日暮里・舎人ライナー share the operator field and are left unpriced. |
| Keikyu | bands + specific fares | Specific fares (品川–横浜 313 and two more) and the airport-line surcharge. |
| Tokyu | bands | 世田谷線 and こどもの国線 are flat fares, priced on their own. |
| Keisei | bands | 成田空港線 and 千原線 have their own tables and are left unpriced. |
| Keio, Seibu (2026-03 table), Odakyu, Sotetsu, Tobu, Keisei Matsudo line (ex-Shin-Keisei), Yurikamome, Rinkai line, Tokyo Monorail (0.5 km zones), TX (2026-03 table), Yokohama Municipal Subway | bands | |

Not priced (no verified table): 北総鉄道, 埼玉新都市交通, 埼玉高速鉄道,
多摩都市モノレール, 富士山麓電気鉄道, 横浜高速鉄道, 流鉄, 舞浜リゾートライン.
Their legs are listed in `unpriced_legs`, never guessed.

## Distances

`data/edge_km_official.json` holds official 営業キロ for 1,101 of the
network's 1,250 edges, taken by `tools/build_official_km.py` from the
cumulative-distance columns of the station tables in Japanese Wikipedia line
articles (transcriptions of operator figures). The other edges use MLIT N02
track geometry, which runs short of 営業キロ (JR 0.86–0.92×, subways
0.75–0.83×), scaled by a per-operator factor (`GEOMETRY_CALIBRATION` in
`src/travel_agent/fares.py`). Fractions of a kilometre round up, as the operators do.

## Combination rules

- Consecutive legs on one operator are priced on their total distance (a
  through journey is one fare), except flat-fare lines and lines outside
  the operator's table, which stay separate units.
- Tokyo Metro ⇔ Toei subway: 70 yen off when the two are transferred
  between directly (at most a station walking link between them).
- JR East 特定区間 and Keikyu specific fares apply when the operator's part
  of the journey starts and ends at the listed pair.

## Blind estimate

`eval/blind_fares.py` drew 140 station pairs at random (seed 20261215), 10
in each of 14 strata of operator mix and transfers, excluding the dev set
and every pair named in a test, and froze the router's predictions at
commit da7399d before any truth was collected. Truth is the operator's own
IC fare between the first and last stations ridden on the frozen route,
one source per pair in `eval/blind/truth.json`.

So far only Toei publishes station-to-station fares that can be fetched
without a key (ODPT). On those 19 pairs the frozen predictions score
**18/19**. The miss, 牛込柳町 → 浜町 (272 vs 220), rides the 大江戸線 the
long way round. Toei publishes one fare per station pair, whichever way
is ridden, and it is the shortest route's (220); the model charged the
distance actually ridden.

The other 121 pairs still need truth. JR East's and Tokyo Metro's sites
refuse automated clients, Tokyo Metro's ODPT data needs a developer key
(`ODPT_API_KEY=... python eval/blind_truth_odpt.py` would fill the Metro
pairs), and the private railways publish distance tables or interactive
searches rather than station-pair data. Because the predictions are frozen,
truth added later still scores them blind. Fare rules added after the
blind score are scored with `score --current` and reported as post-hoc
(dev) numbers.

## History

| Date | Change | Dev-set IC fare exact |
|---|---|---|
| 2026-12-09 | First version: distance bands on geometry kilometres × calibration factor. | — |
| 2026-12-14 | Reference set built: 70 journeys from Yahoo!乗換案内 (`eval/reference/journeys.json`). Called held-out at first; every later change was scored on it, so it is a dev set. | 50/70 |
| 2026-12-14 | Official 営業キロ per edge instead of re-calibrated kilometres; removed a double calibration (東京→三鷹 now 440, not 528). | 64/70 (JR-only 18/22) |
| 2026-12-15 | JR East 特定区間 pair fares; Tokyo Metro shortest-distance rule. | 68/70 (JR-only 21/22) |
| 2026-12-15 | After the blind score: shortest-distance charging for JR East (大都市近郊区間) and Toei; Tokyo Metro transfers through a walk (赤坂見附–永田町, the guide's out-of-gate list) are one fare. Blind set post-hoc 19/19 (dev number). | 69/70 (JR-only 21/22) |
| 2026-12-15 | Router: the fare counts when choosing the route (an extra fare-aware search); JR services split (横須賀線, 中央・総武線各駅停車). 中野→西船橋 now takes the cheaper 東西線 through train, which the reference does not. | 68/70 (JR-only 20/22) |
| 2026-12-15 | JR lines split by the train that runs (京浜東北線, 埼京線, 湘南新宿ライン, 宇都宮線); a second fare-aware search. 渋谷→横浜 now takes the 湘南新宿ライン as the reference does. | 69/70 (JR-only 21/22) |
| 2026-12-15 | Router: candidates on other operators (a search with each operator's fitted boarding charge and rate per km, and one avoiding each operator of the best route), so the fare can decide. 渋谷→横浜 takes the 東横線 (¥309, the reference JR ¥440), 秋葉原→北千住 the 日比谷線 (¥209, the reference TX ¥320). On 300 random pairs a much wider search found a better route for 6; with the time searches alone, for 33 (`eval/route_candidates.md`). Blind set post-hoc 18/19 (dev number): 西高島平→新橋 now leaves the 三田線 at 日比谷 for JR from 有楽町 (¥480), about 5 minutes faster than staying on Toei (¥377); both are priced correctly. | 67/70 (JR-only 20/22) |

Earlier corrections, kept here because the README used to carry them:

- Yokohama Municipal Subway: the README once said the network was missing
  Blue Line stations. The real cause was a display-name clash in the
  network build: the Green Line (line 4) overwrote the Blue Line (line 3).
  Fixed; センター北→新横浜 272 is a test.
- Odakyu was once recorded as "cannot be calibrated" because an anchor
  distance had been mistaken. Re-checked against official kilometres and
  priced like the others.
- The Metro–Toei discount used to apply whenever both operators appeared in
  a journey; 三田線 → JR → 南北線 is not a Metro–Toei transfer. Fixed.
- Flat-fare and out-of-table lines used to merge with the neighbouring
  line of the same operator and take its rule. Fixed.

## Remaining misses (3 of 70)

All are route-choice differences, not fare errors; each fare is right for
its route.

- 渋谷 → 横浜: the router takes 東急東横線 (309) and the reference JR
  湘南新宿ライン (440, the 特定区間 fare).
- 秋葉原 → 北千住: the router takes the 東京メトロ日比谷線 (209) and the
  reference the つくばエクスプレス (320).
- 中野 → 西船橋: the router takes the 東京メトロ東西線 through train (324)
  and the reference JR 中央線快速 + 総武線 (616). Since the fare counts in
  the route choice (¥40 a minute), the much cheaper direct train wins.

表参道 → 大手町 (千代田線, 6.2 km, charged 209 against 178) was the other
miss until the through-walk rule: the shortest Metro path runs 銀座線 to
赤坂見附, through the in-gate transfer to 永田町 and 半蔵門線 to 大手町,
6.0 km, the 1–6 km band.

Three of the hits gained on 2026-12-15 (新宿–八王子, 品川–横浜,
東京–西船橋) are 特定区間 pairs whose fares come from a table. They
check that the rule is applied, not the distance model.
