# Sealed held-out set: protocol

The first held-out set was used up at `e46a1f0`, so the ranking is measured
once more on cases it was not tuned on.

- **Written by the reviewer**, 24 cases. Whoever tunes the ranking has not seen
  them: not the cases, the stations or the expected sights. Before the freeze
  they were told only what the scorer had to support: that some cases set
  `date`, `budget_jpy` or `start_time`, and that some only exclude sights.
- **Committed first**: `eval/plan_golden_sealed.json` holds the file's sha256. It
  was committed before any ranking change of this round.
- **Scored once, by the reviewer, after the ranking is frozen.** The commit of
  the freeze goes into `frozen_at` before the cases are opened.
- **Published whatever the result is**, in `eval/plan_golden_sealed.md` and the
  README. The ranking is not tuned on it afterwards.

How to score:

```bash
python eval/plan_golden.py score sealed PATH --validate   # format and stations; lists unknown sights; plans nothing
python eval/plan_golden.py score sealed PATH              # once
```

The scorer refuses a file with another sha256, a ranking that is not frozen or
has changed since (`src/` or `data/`), a key it does not know, and a second run:
it writes `eval/plan_golden_sealed_run.json` before the first case is planned.

A case is written as in `eval/plan_golden.json` and may override `date`,
`budget_jpy`, `start_time`, `people` and `assume_rain`. It passes when every
expectation it sets holds and the plan has at least one stop, or none if the
case says `"expect_empty": true`. Sights are named as in the catalogue at
`1324634`; `eval/plan_golden_renamed.json` lists those renamed or removed since.

Two mismatches with the file were found with `--validate`, before any case was
planned:

- It labels each case with a `category`, which the scorer refused as an unknown
  key. The key is now accepted and has no effect on the score.
- Its own notes let a case that only excludes sights pass with an empty plan.
  The rule above was committed before any ranking change and is stricter, so it
  gives the official result. The result under the file's rule is reported
  beside it.

Commit messages were edited on 2026-12-16, before the branch was published, to
remove co-author lines. Content, order and dates of the commits did not change,
but every commit id did, and the ids in this repository were updated. The case
file is left as it was, because its sha256 is committed: where it says
`a653c7c`, read `1324634`.
