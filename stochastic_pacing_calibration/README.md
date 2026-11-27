# Stochastic Budget Pacing & pCTR Calibration

Standard-library Python module that adds two ads-quality analyses on top of the pinned, hash-checked iPinYou advertiser 1458 sample used by `public_replay/` (100,000 TRAIN + 100,000 TEST auction requests).

## Run

```sh
python3 stochastic_pacing_calibration/pacing_calibration.py            # 1,000 simulated test days
python3 -m unittest discover -s stochastic_pacing_calibration -v        # 6 unit tests
```

Data downloads to `public_replay/data/` (git-ignored) and must match the SHA-256 hashes in `public_replay/auction_diagnostics.py`.

## Architecture

```
pinned TSV (TRAIN/TEST) -> hash + schema check -> Platt recalibration (TRAIN only)
      -> TEST calibration metrics (log loss, Brier, ECE, AUC, top-decile lift)
      -> 24-slot request-order day model -> Poisson arrivals x lognormal day shock
      -> per-policy base bid chosen on 30 TRAIN-simulated days
      -> 1,000 seeded TEST days x 3 policies -> policy_comparison.csv + validation_summary.json
```

## Methods

| Stage | Formulation |
| :--- | :--- |
| Calibration | `logit(p_cal) = a + b * logit(pCTR)`, fit by Newton-Raphson on TRAIN clicks; ECE uses 10 equal-frequency bins |
| Ranking quality | Mann-Whitney rank AUC (average ranks for ties); top-decile click lift = top-10% CTR / overall CTR |
| Traffic model | Day shock `S ~ LogNormal(-sigma^2/2, sigma)`, sigma = 0.3; slot arrivals `N_s ~ Poisson(lambda_s * S)`; requests bootstrapped within slot |
| Bidding | Linear bid `b = min(300, b0 * pCTR_cal / CTR_train)`, strict second-price win (`bid > market_price`), hard daily budget = 25% of the expected day's logged market-price total |
| Greedy | Bid on every request until budget is exhausted |
| Throttle | Participation probability rescaled each slot toward the remaining per-slot plan (floor 0.05) |
| Feedback | Bid multiplier `m <- clip(m * exp(0.6 * e), 0.2, 3)`, `e` = clipped relative gap between remaining per-slot plan and realized slot spend |

## Results (seed 20261126, 1,000 simulated test days, ~50,000 requests per day)

| Metric | Raw pCTR | Calibrated |
| :--- | ---: | ---: |
| Log loss | 0.005592 | 0.005034 (-10.0%) |
| Expected calibration error | 0.000378 | 0.000269 (-28.7%) |
| Rank AUC | 0.7349 | unchanged (monotone map) |
| Top-decile click lift | 4.62x | 4.62x |

| Policy (TRAIN-selected b0) | Mean clicks/day | CPC (price units) | Budget used | Days exhausted by slot 20 | Pacing RMSE |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Greedy (70) | 13.84 | 56,311 | 91.0% | 31.7% | 0.113 |
| Throttle (70) | 14.08 | 55,159 | 90.7% | 0.0% | 0.062 |
| Feedback (30) | 16.13 | 51,738 | 97.4% | 0.0% | 0.046 |

Feedback vs. greedy: **+16.5% clicks**, **-8.1% CPC**, early budget exhaustion **31.7% -> 0%** of days, pacing RMSE **-59.5%**.

## Scope notes

- The sample has no timestamps; a "slot" is a contiguous request-order block, not a clock hour.
- The supplied pCTR is an upstream model output. Calibration is a monotone post-hoc map, so ranking AUC is unchanged by design.
- Prices remain in the source's integer units; they are not converted to currency.
- Results are a replay/simulation benchmark, not an online experiment.

## Sources

- Primary: iPinYou advertiser 1458 sample from the authors' repository https://github.com/wnzhang/rtbcontrol (commit `56f8aea7b9f67eaf6d8d731fc091016f22f2739d`).
- Backup: BAT auto-bidding benchmark https://github.com/avito-tech/bat-autobidding-benchmark (dataset https://zenodo.org/records/14794182).
