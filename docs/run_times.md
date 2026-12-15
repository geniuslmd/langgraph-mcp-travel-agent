# Run times: model vs timetable (Toei subway)

Written by `python -m tools.toei_run_times` when it replaced the Toei hop
minutes with timetable values. Timetable: Toei weekday train timetables
(ODPT public API, issued 2025-03-17, 2026-03-16, 2026-11-24); per hop, the mean over all
local trains, departure to departure. Model: the hop minutes the network had
before (dwell + km at the subway cruise speed, or an audited value).

| Line | Hops | Matched | Model min | Timetable min | Model / timetable | Largest gap (min) |
|---|---:|---:|---:|---:|---:|---|
| 都営浅草線 | 19 | 19 | 33 | 38 | 0.86 | 五反田–高輪台: 3 vs 1.6 |
| 都営三田線 | 26 | 26 | 43 | 53 | 0.80 | 白金台–白金高輪: 1.7 vs 2.6 |
| 都営新宿線 | 20 | 20 | 37 | 42 | 0.88 | 大島–東大島: 1.9 vs 2.6 |
| 都営大江戸線 | 39 | 38 | 64 | 85 | 0.75 | 大門–赤羽橋: 2 vs 3.2 |

All matched hops: model 177 min vs timetable 219 min (0.81), so the modelled subway minutes run about 19% fast.
The Toei hops now use the timetable means. Tokyo Metro and the other
subway-category lines use the same cruise-speed model and are probably
fast by a similar margin, but their timetables are not public (ODPT key
needed), so they are left as modelled. JR and private-railway minutes are
not checked against any timetable.
