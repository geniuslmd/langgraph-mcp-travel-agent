# Why the planner dropped well-known sights, and what changed

Two rounds: flagships lost to whatever was nearer (first part), then, with fame
counted, sights near the start lost to famous ones far away
([second part](#second-round-foreign-fame-swamped-locality)).

**Result on requests nobody had tuned on: 16 of 24** (a sealed set written by
the reviewer, scored once at the frozen ranking `30cde55`;
[`eval/plan_golden_sealed.md`](../eval/plan_golden_sealed.md)). Run on the same
cases afterwards, not blind, `a74671c` passes 15 and `a653c7c` 13
([`eval/plan_golden_sealed_older.md`](../eval/plan_golden_sealed_older.md)). So
the two rounds below gained one case over `a74671c`. The 54 of 64 on the dev
cases is not an estimate for new requests.

The ranking frozen at `a74671c` passed 10/10 of the first, easier held-out
cases and 7 of a
reviewer's 10 fresh ones; the greedy ranking before it passed 8. It left out
新宿御苑 and 明治神宮 for 新宿 + garden + nature, 深大寺 for 調布 + temple +
nature, 六本木's museums for 六本木 + art. Plans below are for a Wednesday,
09:30, ¥5,000.

## Diagnosis

The objective's terms at `144157a`, for the plan chosen and the best plan
containing the missing sight (`python eval/plan_explain.py --start 調布 --tags
temple,nature --with 深大寺` prints the same for the current code):

| Request | Plan | Value of each stop | Travel cost | Total |
|---|---|---|---|---|
| 新宿, garden+nature, 3 | 外濠公園 → 小石川後楽園 → 千鳥ヶ淵 (chosen) | 63, 70, 60 | 12, 21, 32, home 10 | 86.5 |
| | 新宿御苑 → 外濠公園 → 小石川後楽園 | 67, 53, 70 | 13, 30, 21, home 13 | 82.7 |
| 調布, temple+nature, 3 | 常性寺 → 妙覚寺 → 威光寺 (chosen) | 35, 39, 25 | 5, 17, 4, home 5 | 38.3 |
| | 常性寺 → 大正寺 → 深大寺 | 35, 30, 51 | 5, 13, 32, home 0 | 35.8 |
| 六本木, art, 3 | 国立西洋美術館 → 東京都美術館 → アーティゾン美術館 (chosen) | 70, 60, 51 | 34, 7, 32, home 16 | 61.6 |
| | アーティゾン美術館 → 国立新美術館 → 森美術館 | 70, 60, 51 | 22, 33, 33, home 0 | 55.2 |

(10 per stop also comes off.) In these cases the chosen plan did score higher,
so the search was not the reason; neither were opening hours, the budget or the
cost per stop. Four things were:

1. **The value scale was flat.** Every curated spot was worth 70, and an OSM
   park with a long enough article 66-68. 新宿御苑 counted the same as 千鳥ヶ淵
   and hardly more than 外濠公園, so whatever lay a few minutes nearer won.
2. **The repeat discount followed the visiting order.** The third temple of
   the day kept 0.72 of its value, so 深大寺, best visited last, was worth 51.
3. **Walkable moves were priced as train rides.** Two spots with different
   stations always went walk - train - walk: 森美術館 to 国立新美術館 took 24
   minutes instead of a 10-minute walk, and a sight near the start but nearer
   to another station paid for a ride.
4. **Known sights were missing from the candidates.** Only the 40 nearest OSM
   spots were considered, and 蒲田 has more than 40 temples nearer than
   池上本門寺.

The data had errors too: seven curated positions were 360 m to 2.8 km off
(亀戸天神社 1.5 km, 砧公園 2.8 km), found by comparing them with their Wikipedia
articles.

## Changes (2026-12-15)

- **Value**: a curated spot is worth 40 and an OSM one 15 (30 with an article),
  plus up to 45 by the number of Wikipedia language editions that have an
  article about it, on a log scale (明治神宮 32, 新宿御苑 21, 深大寺 4, 外濠公園 1
  or none). `tools/add_fame.py` reads the count from the article page. Links
  that redirect to a town, go to a section, or name a place elsewhere do not
  count.
- **Repeats**: the best stop for an interest counts in full and the rest are
  discounted, in any order.
- **Travel**: spots are walked between when that takes up to 25 minutes and is
  no slower than the train.
- **Candidates**: also the 20 nearest OSM spots beyond those 40 with an
  article in another language.
- **Search**: a wider beam (24 partial plans, at most 4 ending at one station).
  Under the new objective the old width (6) missed a better plan in some cases;
  [`eval/plan_search_gap.md`](../eval/plan_search_gap.md) compares the current
  beam with an exact solve on every dev case.

**Tried and dropped: article length.** Among sights with no article in another
language, every one with a Japanese article is worth the same, so 調神社 loses
to small shrines a few minutes nearer. Grading the article bonus by the length
of the article's prose (log scale, 200 to 10,000 characters) was meant to tell
them apart. On the 45 dev cases its best setting passed 32, against 36 for the
best flat bonus in the same grid (commit `cd32572`), so the simpler rule stayed.
Only that one scale was tried.

The weights come from a grid search on the dev cases
([`eval/plan_golden_tuning.md`](../eval/plan_golden_tuning.md)); no sight has a
rule of its own. Several settings score within one or two cases of the best, so
the exact weights should not be read as precise.

## Second round: foreign fame swamped locality

With fame measured by language editions, at `a653c7c`:

| Request | Plan | Left out |
|---|---|---|
| 西新井, temple, 5 | 浅草寺, 曹源寺, 寛永寺, 天王寺, 全生庵 | 西新井大師 (1 other language) |
| 亀戸, 本八幡, 飯田橋 and 御茶ノ水, shrine, 3 | 神田明神 → 東京大神宮 → 靖國神社, each time | 亀戸天神社, 葛飾八幡宮 |

Two causes. Editions in other languages say how well known a place is abroad:
西新井大師 has one, though its Japanese article was read 23,785 times in a year,
more than 東京都庭園美術館's, which has ten. And nothing but the travel cost
spoke for a place near the start, which a cluster of famous sights pays for
easily.

- **Fame** is now the yearly reads of the Japanese article (2025-12 to 2026-11,
  `data/wiki_views.json`), on a log scale from 1,000 to 100,000, worth up to 60.
- **Locality**: the fame part is divided by 1 + t/30, t being the minutes from
  the start station.

Six variants were compared on 64 dev cases, with the rule for choosing
committed before the first run ([`eval/plan_variants.md`](../eval/plan_variants.md)).
Four came first. Neither change helps much alone (page views 48 at best,
locality 48, no change 46); together they passed 55, but 大宮 + park then
stopped after one park, since discounting the whole value by distance charges
for it twice. That breaks a regression test, so the rule excluded it. Two ways
around that were declared and run next. The one used, discounting only the fame
part, passed 54, the most of any setting that breaks no test.

Data changes made with it:

- A link to an article that covers several sites is kept if one of them is
  the spot (松陰神社 in 世田谷 and 萩, its reads shared between the two), or if the
  article names the spot's station.
- A spot that is only a part of what its article is about (東京駅丸の内駅舎 and
  東京駅, KITTE丸の内 and JPタワー, and six more, listed in `data/tier1_wiki.json`)
  gets the reads of a page of its own name, if there is one, and nothing from
  the whole.
- Places OpenStreetMap maps as closed to visitors are not planned: 宮中三殿,
  大勝院 and 東横神社.
- A park mapped in parts (芝公園, 青山公園) is planned once.
- 新宿御苑 had no garden tag, so 新宿 + garden could not find it.

## What the sealed set says

| Category | `a74671c` | `a653c7c` | `30cde55` |
|---|---|---|---|
| international | 2/4 | 2/4 | 2/4 |
| famous in Japan | 4/5 | 2/5 | 4/5 |
| parks and gardens | 2/4 | 3/4 | 4/4 |
| museums | 1/3 | 1/3 | 2/3 |
| several tags | 2/3 | 1/3 | 2/3 |
| budget, time or closing-day constraint | 4/5 | 4/5 | 2/5 |
| **all** | 15/24 | 13/24 | **16/24** |

The official rule fails an empty plan. Under the case file's own rule, where a
case that only excludes sights passes with one, it is 17/24.

Three cases pass at both older versions and fail now: h2-03, h2-22 and h2-23.
In each, the older plans had 築地場外市場 or 東京都庁展望室, two of the spots that no
longer take the fame of the whole they belong to. That may be the cause; it was
not tested, and nothing was changed for it.

## Known limits

- A sight of middling fame can still lose to a cluster of famous ones 15 to 25
  minutes away: 高岩寺 from 巣鴨 (by 0.6 points), 亀有香取神社, 目黒不動, 川口神社,
  阿佐谷神明宮. Most of the dev misses are of this kind. No term was added for them.
- Reads count readers, not visitors: 靖國神社 is read about for other reasons than
  a visit.
- A part of a famous whole has only the reads of its own page, often none
  (東京都庁展望室 0, 築地場外市場 432).
- A recent attraction can read low over a year (渋谷スカイ 8,086, チームラボプラネッツ
  7,160).
- 18 tier-1 entries without an article of their own (shopping streets, walks)
  and OSM spots without a Wikipedia tag have no fame at all. Short articles
  known in no other language were not looked up (`STUB_CHARS`).
- "Closed to visitors" is only as good as OpenStreetMap's access tags. A place
  closed in fact but not tagged so is still planned.
- Candidates beyond the 40 nearest OSM spots still need an article in another
  language.
- FAME_VALUE and LOCAL_MIN were chosen on the dev cases, so 54 of 64 is not an
  estimate of accuracy; the sealed set's 16 of 24 is, a rough one
  at that size.
- The remaining dev misses are in `eval/plan_golden_dev.md`.
- The dev cases are used for tuning, and the held-out set was used up at
  `a74671c`. While the ranking was being changed, the plans for 押上 + viewpoint
  (the same request as held-out `oshiage-viewpoint`) and 両国 + museum, history
  (close to `ryogoku-museum`) were also read by eye; nothing was changed
  because of them. Only new cases can measure a later ranking.
