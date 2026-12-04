# Evaluation: payment-propensity score

Synthetic data. One author wrote both the data generator and the model, so the model is being tested on patterns its author put there. Treat these numbers as a check that the pipeline works and is honest about time, not as evidence of accuracy on real customers.

## Setup

- Data: `ar-aging generate --seed 7`, 12 fictional customers, 653 invoices, as of 2026-11-30.
- Target: an open invoice, observed on a date t (issue date, due date, or 30/60/90 days past due), is paid in full by t + 30 days.
- Time split: train on snapshots whose outcome was known by 2026-05-31 (881 rows, 52% positive); test on snapshots observed after it (272 rows, 51% positive).
- Calibration: Platt scaling fitted on the latest 20% of the training rows, which the weights did not see.
- AUC is computed in `stats.auc` (rank-sum, ties counted half) and checked in tests against a brute-force pairwise count.

## Results on the test window

| Model | AUC | Brier | ECE |
|---|---:|---:|---:|
| Propensity model (logistic + Platt, this repo) | 0.778 | 0.183 | 0.103 |
| Same model before Platt scaling | 0.778 | 0.186 | 0.092 |
| Naive baseline: "last invoice was late" | 0.573 | 0.241 | 0.005 |
| Constant base rate from training | 0.500 | 0.250 | 0.012 |
| scikit-learn LogisticRegression (C=1, same features) | 0.794 | 0.182 | 0.095 |
| scikit-learn HistGradientBoosting (same features) | 0.760 | 0.217 | 0.172 |

Lower Brier and ECE are better. ECE is the count-weighted gap between predicted and observed rates over ten equal-width bins.

## Calibration table (propensity model, test window)

| Predicted range | Rows | Mean predicted | Observed |
|---|---:|---:|---:|
| 0.0 to 0.1 | 12 | 0.09 | 0.00 |
| 0.1 to 0.2 | 46 | 0.13 | 0.00 |
| 0.2 to 0.3 | 14 | 0.25 | 0.57 |
| 0.3 to 0.4 | 19 | 0.33 | 0.37 |
| 0.4 to 0.5 | 5 | 0.45 | 0.80 |
| 0.5 to 0.6 | 54 | 0.57 | 0.67 |
| 0.6 to 0.7 | 53 | 0.64 | 0.57 |
| 0.7 to 0.8 | 38 | 0.74 | 0.74 |
| 0.8 to 0.9 | 14 | 0.84 | 0.93 |
| 0.9 to 1.0 | 17 | 0.95 | 0.76 |

## Stability across generator seeds

Same split, five different synthetic histories (scikit-learn not run here).

| Model | Mean AUC | Std dev |
|---|---:|---:|
| Propensity model (logistic + Platt, this repo) | 0.791 | 0.035 |
| Naive baseline: "last invoice was late" | 0.605 | 0.020 |

## Learned weights (standardised features, before Platt scaling)

| Feature | Weight |
|---|---:|
| late_share | -1.296 |
| days_to_due | -1.262 |
| history | +0.341 |
| avg_days_late | +0.297 |
| seasonal | -0.215 |
| overdue_1_30 | +0.127 |
| frac_paid | +0.125 |
| month_cos | -0.094 |
| overdue_31_plus | -0.085 |
| recent_trend | -0.041 |
| size_ratio | -0.040 |
| partial_rate | -0.022 |

Positive weights raise the chance of payment within 30 days.

Reproduce with `ar-aging eval --out eval/results.md`.
