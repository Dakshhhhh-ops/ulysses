# Peeking on real users

The other calibration numbers in this repository come from simulated synthetic units ([STATISTICS.md](STATISTICS.md)). This page answers "but that is all simulated traffic" with recorded behaviour of real users from three public A/B datasets, run through the same engine: Flagsmith's unmodified `api/experimentation/stats.py` and `constants.py` (v2.295.2, loaded and pinned by SHA-256 exactly as `ulysses calibrate offline` loads them), and the Ulysses contract (`decision.evaluate`, Lan-DeMets O'Brien-Fleming spending, two-sided, alpha 0.05 by default; alpha 0.10 is the like-for-like level of Flagsmith's 95%/5% thresholds).

The short version:

| Real-data test | Flagsmith, stop at the first look over 95% (or under 5%) | Ulysses contract, alpha 0.05 |
|---|---|---|
| A/A, one real arm split at random (14,000 runs over 7 arm/metric pairs, 30 looks) | ships a do-nothing variation in 18.3% | 2.0% |
| Cookie Cats, gate 40 (worse on retention), 500 random arrival orders each | first call is Winning, shipping the worse gate, in 3.8% (day 1) and 1.2% (day 7) | 0 of 500 on both |
| Hillstrom, Mens vs Womens e-mail purchase, file order | Losing at look 2; it ends Winning at 99.9% | win at look 22 |
| ASOS, 99 real comparisons read at every real checkpoint | 16 of 35 first Winning calls are not Winning at the final read | 1 of 15 wins is not Winning at the final read |

```
uv run python -I scripts/realdata_backtest.py --download --flagsmith-src <Flagsmith checkout>
```

downloads each file into its own git-ignored directory under `.run/datasets/<name>/`, refuses a file whose SHA-256 differs from the pinned one, parses it as CSV text, and writes `data/realdata-replay.json`, `data/realdata-aa.json` and `data/realdata-asos.json` (aggregate counts and Flagsmith's chance to win per look only; no per-user row is committed). `--only tables` reprints the tables below from those files. Code: `src/ulysses/calibrate/realdata.py`; tests on small made-up fixtures: `tests/test_realdata.py`.

## The datasets

| Dataset | What it is | Rows | Order | License |
|---|---|---|---|---|
| Cookie Cats ([file](https://raw.githubusercontent.com/ryanschaub/Mobile-Games-A-B-Testing-with-Cookie-Cats/master/cookie_cats.csv); from the [DataCamp project](https://www.datacamp.com/projects/184), also on Kaggle) | Real players of Tactile Entertainment's mobile game. Control: first gate at level 30; treatment: level 40. Day-1 and day-7 retention. | 90,189 players | File order (ascending player id); no install time | None stated by the publisher |
| Hillstrom MineThatData e-mail challenge ([file](http://www.minethatdata.com/Kevin_Hillstrom_MineThatData_E-MailAnalytics_DataMiningChallenge_2008.03.20.csv), [page](https://blog.minethatdata.com/2008/03/minethatdata-e-mail-analytics-and-data.html)) | 64,000 retail customers randomised to a Mens e-mail, a Womens e-mail or no e-mail. Website visit and purchase in the following two weeks. | 64,000 customers | File order; no time | None stated; published by the author for open download and analysis |
| ASOS Digital Experiments ([OSF](https://osf.io/64jsb/), [paper](https://arxiv.org/abs/2111.10198)) | 78 real ASOS.com experiments (99 treatment-control comparisons), cumulative per-arm counts and means at 12- or 24-hour checkpoints. Metric 1, the binary one. | 6,039 checkpoints | Real time order | CC BY 4.0 |

Pinned SHA-256: Cookie Cats `5ab54d76...42c46bd`, Hillstrom `0e589332...4f291aece`, ASOS `aa0cc3f8...10651ce22` (full values in `scripts/realdata_backtest.py` and each JSON's `sources`). The Cookie Cats and Hillstrom files carry no license, so only derived aggregate numbers are committed here. The Udacity `ab_data.csv` landing-page file was considered and not used: its origin is not documented (it may be generated) and it has no license.

What "real" means here. The users, their arm and whether they converted are as published. Cookie Cats and Hillstrom have no arrival timestamps, so the replay takes file order as the arrival order and the order bootstrap below checks that nothing hangs on it. ASOS has true time order but only aggregates.

## 1. The real experiments, replayed

Each comparison is read at 30 looks evenly spaced in the smaller arm's count (the contract's planned counts, ceil(j x H / 30) with H the smaller arm's final count). "First 95%/5% call" is the first look at which Flagsmith's chance to win is over 95% (Winning) or under 5% (Losing): where someone following the glossary's "safe to check whenever you like" would stop. "Final read" is the single read with every user in.

| Comparison | Users (control / treatment) | Rate (control / treatment) | Flagsmith's first 95%/5% call | First look over 95% | Final read | Contract alpha 0.05 | Contract alpha 0.10 |
|---|---|---|---|---|---|---|---|
| cookie_cats: gate_40 vs gate_30, retention_1 | 44,700 / 45,489 | 44.82% / 44.23% | Losing at look 27 | never | Losing (3.6%) | no decision | no decision |
| cookie_cats: gate_40 vs gate_30, retention_7 | 44,700 / 45,489 | 19.02% / 18.20% | Losing at look 2 | never | Losing (0.1%) | loss at look 17 | loss at look 16 |
| hillstrom: Mens E-Mail vs No E-Mail, visit | 21,306 / 21,307 | 10.62% / 18.28% | Winning at look 1 | 1 | Winning (100.0%) | win at look 5 | win at look 4 |
| hillstrom: Mens E-Mail vs No E-Mail, conversion | 21,306 / 21,307 | 0.57% / 1.25% | Winning at look 5 | 5 | Winning (100.0%) | win at look 15 | win at look 13 |
| hillstrom: Womens E-Mail vs No E-Mail, visit | 21,306 / 21,387 | 10.62% / 15.14% | Winning at look 1 | 1 | Winning (100.0%) | win at look 6 | win at look 6 |
| hillstrom: Womens E-Mail vs No E-Mail, conversion | 21,306 / 21,387 | 0.57% / 0.88% | Winning at look 12 | 12 | Winning (99.9%) | win at look 21 | win at look 19 |
| hillstrom: Mens E-Mail vs Womens E-Mail, visit | 21,387 / 21,307 | 15.14% / 18.28% | Winning at look 3 | 3 | Winning (100.0%) | win at look 11 | win at look 10 |
| hillstrom: Mens E-Mail vs Womens E-Mail, conversion | 21,387 / 21,307 | 0.88% / 1.25% | Losing at look 2 | 16 | Winning (99.9%) | win at look 22 | win at look 21 |

What this shows on real users:

- **Cookie Cats, day-1 retention.** Moving the gate lowers retention by 1.3% relative (44.82% to 44.23%). Flagsmith says nothing until look 27 and ends Losing (3.6%); the default contract does not decide (z about 1.80 against a final boundary of 2.14), and keeps control. A real case where the contract's stricter level costs a call: the effect is small.
- **Cookie Cats, day-7 retention.** Lower by 4.3% relative. Flagsmith reads Losing at look 2; the contract calls the loss at look 17 (alpha 0.05) and 16 (alpha 0.10). Same answer, later.
- **Hillstrom.** Every e-mail effect is large and every comparison ends Winning. The contract calls each win, at looks 5 to 22; Flagsmith's first read over 95% comes at looks 1 to 16. On five of the six, Flagsmith's first call is that Winning; the sixth is next.
- **Hillstrom, Mens vs Womens e-mail, purchase.** The one wrong-way flash in the row-order replays: Flagsmith reads **Losing at look 2** (the Mens e-mail looks worse), then crosses to Winning at look 16 and ends Winning (99.9%). The first-95%/5% rule would have stopped at look 2 and kept the worse e-mail. The contract never stopped on the wrong side and called the win at look 22.

### Order bootstrap

Because Cookie Cats and Hillstrom have no timestamps, the same real users with their real arms were also put in 500 random arrival orders each (fixed seeds 7000 to 7007) and read the same way.

| Comparison | First call Winning | First call Losing | Final read Winning / Losing | Contract 0.05 win / loss | Contract 0.10 win / loss |
|---|---|---|---|---|---|
| cookie_cats: gate_40 vs gate_30, retention_1 | 3.8% (2.5-5.9) | 96.2% (94.1-97.5) | 0.0% / 100.0% | 0.0% / 12.6% | 0.0% / 49.4% |
| cookie_cats: gate_40 vs gate_30, retention_7 | 1.2% (0.5-2.6) | 98.8% (97.4-99.5) | 0.0% / 100.0% | 0.0% / 100.0% | 0.0% / 100.0% |
| hillstrom: Mens E-Mail vs No E-Mail, visit | 100.0% (99.2-100.0) | 0.0% (0.0-0.8) | 100.0% / 0.0% | 100.0% / 0.0% | 100.0% / 0.0% |
| hillstrom: Mens E-Mail vs No E-Mail, conversion | 99.4% (98.2-99.8) | 0.6% (0.2-1.8) | 100.0% / 0.0% | 100.0% / 0.0% | 100.0% / 0.0% |
| hillstrom: Womens E-Mail vs No E-Mail, visit | 100.0% (99.2-100.0) | 0.0% (0.0-0.8) | 100.0% / 0.0% | 100.0% / 0.0% | 100.0% / 0.0% |
| hillstrom: Womens E-Mail vs No E-Mail, conversion | 97.6% (95.9-98.6) | 2.4% (1.4-4.2) | 100.0% / 0.0% | 100.0% / 0.0% | 100.0% / 0.0% |
| hillstrom: Mens E-Mail vs Womens E-Mail, visit | 99.8% (98.9-100.0) | 0.2% (0.0-1.1) | 100.0% / 0.0% | 100.0% / 0.0% | 100.0% / 0.0% |
| hillstrom: Mens E-Mail vs Womens E-Mail, conversion | 98.0% (96.4-98.9) | 2.0% (1.1-3.6) | 100.0% / 0.0% | 100.0% / 0.0% | 100.0% / 0.0% |

The two Cookie Cats rows are the "false ship" numbers on a real experiment: gate 40 is worse on both retention metrics with every user in (the final read is Losing in 100% of orders), yet the first-95% rule's first call is **Winning in 3.8% of orders for day-1 retention and 1.2% for day-7**, which would ship the worse gate. The contract shipped it in **0 of 500** orders on either metric at either alpha. The price is the day-1 metric: the default contract calls that loss in only 12.6% of orders (49.4% at alpha 0.10), where the first rule called it in 96.2%. On Hillstrom the first rule's wrong-way first call (Losing for an e-mail that wins at the end) appears in 0% to 2.4% of orders; the contract makes the right call in 100% of orders on all six.

## 2. Real-data A/A: one arm split in two

For each row, one arm's real users are kept in their file order and split by complete randomisation into two halves of equal size (2,000 different splits, fixed seeds 9100 to 9106), then read at the same 30 looks. Both halves are the same real people under the same treatment, so every Winning is a false ship. Only the split is randomised; who converted is real.

| Users split | Rate | Conversions per arm at the horizon | First 95%/5% rule: false Winning | Any look over 95% | Final read only: false Winning | Contract 0.10: false win | Contract 0.05: false win | Any false call: first rule / contract 0.05 |
|---|---|---|---|---|---|---|---|---|
| cookie_cats gate_30, retention_1 (44,700) | 44.82% | 10,017 | 21.6% (19.9-23.5) | 22.2% (20.5-24.1) | 5.6% (4.7-6.7) | 5.6% (4.7-6.7) | 2.9% (2.3-3.8) | 47.1% / 5.7% |
| cookie_cats gate_30, retention_7 (44,700) | 19.02% | 4,251 | 20.5% (18.8-22.3) | 21.1% (19.3-22.9) | 5.5% (4.6-6.6) | 4.8% (3.9-5.8) | 2.6% (2.0-3.5) | 45.1% / 5.1% |
| cookie_cats gate_40, retention_1 (45,489) | 44.23% | 10,059 | 21.2% (19.5-23.1) | 21.7% (20.0-23.6) | 4.2% (3.4-5.2) | 4.5% (3.7-5.5) | 2.4% (1.8-3.1) | 46.0% / 5.7% |
| cookie_cats gate_40, retention_7 (45,489) | 18.20% | 4,139 | 20.6% (18.9-22.5) | 21.3% (19.6-23.2) | 4.6% (3.8-5.6) | 4.2% (3.4-5.2) | 2.1% (1.5-2.8) | 46.7% / 5.1% |
| hillstrom No E-Mail, visit (21,306) | 10.62% | 1,131 | 18.5% (16.9-20.3) | 18.9% (17.2-20.7) | 3.4% (2.6-4.2) | 3.1% (2.5-4.0) | 1.7% (1.2-2.4) | 47.1% / 5.0% |
| hillstrom Mens E-Mail, visit (21,307) | 18.28% | 1,947 | 20.2% (18.4-22.0) | 20.4% (18.7-22.2) | 4.7% (3.9-5.7) | 4.0% (3.2-4.9) | 1.9% (1.4-2.6) | 47.6% / 5.0% |
| hillstrom No E-Mail, conversion (21,306) | 0.57% | 61 | 5.5% (4.6-6.6) | 5.5% (4.6-6.6) | 2.7% (2.1-3.5) | 1.3% (0.9-1.9) | 0.2% (0.1-0.6) | 35.1% / 6.2% |

Pooled over the 7 splits (14,000 A/A runs): the first-95% rule ships 2,563 (18.3%), the final read alone 614 (4.4%), the contract at alpha 0.10 550 (3.9%) and at alpha 0.05 278 (2.0%).

On real users the picture matches the simulation. Reading Flagsmith's 95% at each of 30 looks and stopping at the first call ships a do-nothing variation in 18.5% to 21.6% of splits wherever conversions are plentiful (Cookie Cats, Hillstrom visits); reading once at the end ships 3.4% to 5.6%; the default contract ships 1.7% to 2.9%, within or near its 2.5% per-side budget (the 2.9% row's interval, 2.3-3.8, includes it). At the like-for-like alpha 0.10 the contract ships 3.1% to 5.6%, about what one final read does, while still allowing 30 looks. Hillstrom purchases are the sparse case (61 conversions per arm at the horizon, so Flagsmith's 5-conversion floor hides the early looks): every rule ships less there, the first-call rule 5.5%, the contract 0.2%, but the contract's false losses rise (6.2% any false call against its 5% budget), the low-count behaviour [LIMITATIONS.md](LIMITATIONS.md) already describes. Pooled over all 14,000 real-data A/A runs: first-95% rule **18.3%** false ships, final read alone 4.4%, contract alpha 0.10 3.9%, contract alpha 0.05 **2.0%**.

Two things these rows do not show. They are A/A splits of one arm, so they say nothing about power on real effects (section 1 does that). And because the halves are random subsets of the same users, they test the stopping rules on real outcome distributions and real ordering, not on any drift between arms over time.

## 3. ASOS: real experiments, real checkpoints

For each of the 99 ASOS comparisons Flagsmith is read at every published checkpoint (2 to 246 of them, every 12 or 24 hours), as a dashboard user checking twice a day would see it. The contract plans min(checkpoints, 30) looks evenly spaced to the final smaller-arm count and counts a checkpoint once it reaches the next planned count (a late look gets the boundary for the fraction it actually has). There is no ground truth here: the final read, with every user in, is the reference.

| | Count |
|---|---|
| Final read Winning / Losing / no clear result | 19 / 14 / 66 |
| Flagsmith crossed 95% or 5% at some checkpoint (first call) | 64 |
| ... first call Winning | 35 |
| ... first call Winning, but not Winning at the final read | 16 |
| ... first call (either side) not matching the final read | 31 |
| Over 95% at some checkpoint, not Winning at the final read | 17 |
| Contract alpha 0.05: win / loss / no decision | 15 / 12 / 72 |
| Contract alpha 0.05: win not Winning at the final read / loss not Losing at it | 1 / 0 |
| Contract alpha 0.1: win / loss / no decision | 18 / 13 / 68 |
| Contract alpha 0.1: win not Winning at the final read / loss not Losing at it | 1 / 0 |

Reading it: Flagsmith's 95%/5% line was crossed at some checkpoint in 64 of 99 comparisons. In **31 of those 64 the first call did not match the final read**, and **16 of the 35 first calls that read Winning were not Winning at the end** (17 comparisons were over 95% at some checkpoint and not Winning at the end). The contract at alpha 0.05 called 15 wins and 12 losses; **one** win (experiment `0bad33`, variant 1) was not Winning at the final read (91.3% there), and every loss was Losing at the end. Comparisons in one ASOS experiment share a control and are scored one by one, with no multiple-comparison split.

## Limits of this evidence

- Three datasets, two with no timestamps. File order stands in for arrival order on Cookie Cats and Hillstrom; the order bootstrap covers other orders but cannot recreate time effects (weekday, novelty) that a real timestamp would carry. ASOS carries those, but only in aggregate.
- Cookie Cats and Hillstrom have no license; only aggregate results are committed. ASOS is CC BY 4.0.
- Hillstrom's purchase rate is 0.57% in the no-e-mail arm: about 61 conversions per arm at the A/A horizon, under the 100 expected conversions per arm the service asks signers to justify (see [LIMITATIONS.md](LIMITATIONS.md)). It is reported because it is real, and it is the hardest case for the asymptotic guarantee.
- The final read is not the truth. Where this page says a first call "did not match the final read", the final read is the best available reference, not a known effect.
- These are backtests of the decision rules on recorded data, not live experiments through a Flagsmith instance.
