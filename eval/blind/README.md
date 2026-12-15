# Blind fare set

`pairs.json` holds 140 station pairs drawn at random (seed 20261215), ten per
stratum (operator mix × transfers), with the router's route and IC fare
frozen at commit 19bf4f3. The fare model was then changed; the frozen
predictions were not. The score is the share of frozen fares that equal the
official IC fare for the same route.

| File | What |
|---|---|
| `pairs.json` | Pairs and frozen predictions (`python eval/blind_fares.py sample`, once) |
| `truth.json` | Official fares read from ODPT (Toei only so far), with source and date |
| `score.md` | Blind score over `truth.json` (`python eval/blind_fares.py score`) |
| `manual_lookup.csv` | The 121 pairs without truth, to be filled by hand |
| `manual_score.md` | Score of the filled rows, per stratum (`python eval/blind_manual.py score`) |

## Filling `manual_lookup.csv` by hand

The JR East and Tokyo Metro sites refuse automated clients, Metro's ODPT
data needs a key, and the private railways publish fare search forms. So a
person looks these fares up. Aim for at least 60 rows, spread across the
strata: the JR, Metro, private and mixed strata have no truth at all yet.

For each row:

1. Price the route in `route_to_price`, not the cheapest route. That is
   the route the router chose at the frozen commit, and the score measures
   the fare calculation for that route. Ignore `徒歩連絡` legs (walks).
   Where the route changes operator, add up each operator's IC fare
   (subtract ¥70 for a direct Tokyo Metro ⇄ Toei transfer).
2. Use the operators' own fare pages or fare search, with the IC fare (IC
   運賃), adult, for travel on the day you look it up:
   - JR East: the fare search on jreast.co.jp (きっぷ・運賃), or the fare
     tables in the station;
   - Tokyo Metro: tokyometro.jp 運賃 (乗換案内 / 運賃検索);
   - private railways: each operator's 運賃検索 page;
   - a multi-operator route: each operator's fare for its own section.
   Do not use Yahoo!乗換案内, NAVITIME, Jorudan or other aggregators. Their
   data is not the operators' own, and their terms do not cover reuse here.
3. Fill `fare_ic_jpy` (whole yen), `source` (the page URL or the name of
   the printed table) and `checked` (YYYY-MM-DD). Use `note` for anything
   unusual, such as a fare that differs by route or a 特定区間 fare.
4. Leave a row empty if you cannot price that exact route. An empty row
   counts as not looked up, never as a guess.

Then run:

```bash
python eval/blind_manual.py score
```

It refuses rows with a fare but no source or date. It writes
`manual_score.md` with the result per stratum, both for the hand-looked-up
rows alone and together with the ODPT truth. Commit the CSV and the score
together. Do not change the predictions in `pairs.json`. If the code is
changed afterwards, re-scoring it on these pairs is a post-hoc (dev)
number, as in `score.md`.
