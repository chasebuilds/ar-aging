# ar-aging

Accounts receivable aging and collections for small businesses. It reads invoice and payment exports, applies every payment and credit memo, ages what is still open, and checks that the aging ties out to the cent. On top of that it computes DSO two ways, CEI and days to pay, scores each open invoice for its chance of being paid in the next 30 days (with the reasons behind each score), and drafts polite reminder letters on a schedule you set in TOML. It writes CSV, JSON, XLSX, an ICS calendar of follow-ups, and a self-contained HTML report.

It never sends anything. Every letter is a draft for you to read, edit and send yourself.

It pairs with [ledger-recon](https://github.com/chasebuilds/ledger-recon), which matches a bank statement to the books, and [receipt-cat](https://github.com/chasebuilds/receipt-cat), which categorizes transactions. ar-aging covers the money customers still owe you.

> **Not legal or accounting advice.** Rules on collecting debts vary by country, state and type of debt. As general information only: in the United States the Fair Debt Collection Practices Act (FDCPA) applies mainly to third-party debt collectors, not to a business collecting its own invoices, but some state laws reach further. Check with a qualified professional before you escalate a collection.

![ar-aging HTML report, overview](docs/report-overview.png)

| Aging by customer | Propensity worklist |
|---|---|
| ![Aging view](docs/report-aging.png) | ![Worklist view](docs/report-worklist.png) |
| **DSO trend** | **Dunning calendar** |
| ![Trend view](docs/report-trend.png) | ![Dunning view](docs/report-dunning.png) |

The screenshots show the report for the synthetic demo business (`ar-aging generate`). Every customer is invented, and every email address is at example.com.

## Install

```bash
pip install -e .              # no runtime dependencies beyond the standard library
pip install -e ".[dev]"       # pytest and ruff
pip install -e ".[xlsx]"      # optional: openpyxl, for aging.xlsx
pip install -e ".[baseline]"  # optional: scikit-learn, only used by `eval` as a comparison
```

Python 3.11 or newer. The logistic regression, AUC, calibration and ICS writer are all written in plain Python, so numpy is not needed.

## Usage

```bash
# Synthetic history for a fictional business: 12 customers, 24 months, as of 2026-11-30.
ar-aging generate --out data

# Aging by customer with the reconcile check. Exit code 2 if it does not reconcile.
ar-aging age --data data --out out/aging            # aging_summary.csv, aging_detail.csv, aging.json, aging.xlsx
ar-aging age --data data --as-of 2026-09-30 --basis invoice --buckets 15,30,60

# DSO (standard and countback), CEI, days to pay per customer, and a 12-month trend.
ar-aging metrics --data data --out out

# Probability each open invoice is paid within 30 days, with its top three reasons.
ar-aging score --data data --top 10 --out out --model out/model.json

# Reminder drafts, hold list, escalations and an ICS of follow-ups. Drafts only.
ar-aging dunning --data data --rules examples/dunning.example.toml --out out/dunning

# Everything in one HTML page.
ar-aging report --data data --out out/report.html

# Time-split evaluation of the score (writes eval/results.md).
ar-aging eval --out eval/results.md
```

`--data DIR` reads `DIR/invoices.csv` and `DIR/payments.csv`. You can instead pass `--invoices FILE` and `--payments FILE`, or `--qb FILE` for a QuickBooks-shaped export. Every command takes `--as-of`; the default is the latest date in the data.

### Input files

**Generic CSV.** Any CSV with a header row. Columns are found by name: an invoice file needs an id, customer, date and amount (a due date is optional and defaults to the invoice date); a payments file needs a customer, date and amount, with optional `type` (payment or credit memo) and `reference` (invoice ids separated by `;` or `|`). One file can hold both if it has a type column. Comma, semicolon and tab delimiters are detected, and so are ISO, US and day-first dates. If detection gets something wrong, override it:

```bash
ar-aging age --invoices sales.csv --inv-map "id=Doc No,amount=Gross,due=Payable By" \
             --payments receipts.csv --pay-map "reference=Applied To" --date-format %d/%m/%Y
```

Mapping values are column names or 0-based column indexes. Samples: `examples/invoices.sample.csv`, `examples/payments.sample.csv`.

**QuickBooks-shaped CSV.** Two readers follow the column layouts described in public help pages for the "A/R Aging Detail" report (a title block with "As of ...", then Date, Transaction Type, Num, Customer, Due Date, Amount, Open Balance, grouped by past-due section with subtotal rows) and the "Invoice List" report (Date, Num, Customer, Due Date, Amount, Open Balance). They are *shaped like* those exports. They have not been tested against real QuickBooks files, and a real export may differ by version, region and settings. These reports carry open balances, not payment history, so money already received is recorded as one payment per invoice dated the report date, and unapplied payment rows stay unapplied. Metrics that need history (DSO trend, days to pay, the score) are not meaningful from them. Samples: `examples/qb_aging_detail.sample.csv`, `examples/qb_invoice_list.sample.csv`.

## How payments are applied

Events are processed in date order, invoices before money on the same day.

1. A payment or credit memo first pays the invoices it references, if they belong to the same customer and were issued by then.
2. The rest pays that customer's open invoices oldest due date first (FIFO), then invoice date, then id. Disputed invoices are skipped here; a customer withholding on a dispute pays it only by reference.
3. Anything still left (an overpayment, or a credit memo with nothing to apply to) becomes an unapplied credit on the account. It is shown as its own negative `unapplied` column and is not spent on later invoices automatically.

A partial payment leaves the invoice open with a lower balance. A reference to an unknown invoice, or to another customer's invoice, is ignored with a warning.

## Aging and the reconcile check

Days past due are counted from the due date (or the invoice date with `--basis invoice`) to the as-of date. With the default edges `30,60,90` the buckets are:

| Bucket | Days |
|---|---|
| current | 0 or fewer (not yet due, or due today) |
| 1-30 | 1 to 30 |
| 31-60 | 31 to 60 |
| 61-90 | 61 to 90 |
| 90+ | 91 and more |

`--buckets 15,45` gives current, 1-15, 16-45 and 45+. The exact-day edges are covered by tests.

Every aging run checks:

```
aging total = open invoice balances - unapplied credits
            = invoices - payments - credit memos     (everything dated on or before the as-of date)
```

If the two sides differ, an export is missing rows or has duplicates. A randomized property test checks this invariant on 300 generated books with partial payments, overpayments, credit memos, bad references and random bucket edges.

## Metrics and formulas

**DSO, standard.** `DSO = ending A/R / credit sales in the period x days in the period`, with a 90-day period ending on the as-of date (`--period` changes it). It answers "how many days of recent sales are still unpaid". It moves when sales move: a big sales month lowers it even if nobody paid faster.

**DSO, countback.** Start from ending A/R and walk back one calendar month at a time (the current month counts from the 1st to the as-of date). While the A/R left is at least that month's sales, subtract the sales and add all of the month's days. In the first month where it is less, add only that fraction of the month's days. The result ties each dollar owed to the sales that created it, so it is not flattered by a strong month. Example from the tests: A/R 4,500, March sales 3,000, February sales 2,000 gives 31 days for March plus 28 x 1,500 / 2,000 = 21 days for February, so 52 days. The standard formula on the same data gives 4,500 / 6,000 x 90 = 67.5 days.

**CEI, collection effectiveness index.**

```
CEI = (beginning A/R + credit sales - ending total A/R)
    / (beginning A/R + credit sales - ending current A/R) x 100
```

Beginning A/R is measured at the end of the day before the period starts, and "current" means not yet past due at the period end. 100% means everything that could have been collected was. In the hand-computed test case (begin 2,000, sales 3,000, end 4,500, end current 3,000) CEI is 500 / 2,000 = 25%.

**Days to pay.** For each fully paid invoice, the payment date (when the balance reached zero) minus the invoice date. Days late is the same against the due date, so negative means early. Reported per customer as a simple mean, an amount-weighted mean and the share paid late.

**Trend.** Each month end over the last 12 months: A/R, share past due, both DSOs, and the month's CEI.

## Payment-propensity score

The score is the calibrated probability that an open invoice is paid in full within the next 30 days.

- **Training rows.** Each past invoice is observed at its issue date, its due date, and 30, 60 and 90 days past due, whenever it was still open then. The label is whether it was fully paid within 30 days of that date. Features at a date t use only invoices paid by t and payments dated by t, and a test checks that removing every event after t leaves the features unchanged.
- **Features**, per customer and invoice: days until due, and days overdue split into two hinge pieces (first 30 days, beyond 30), so "a little late" and "stalled" can pull in opposite directions; average days late and share paid late, both shrunk toward a prior when the history is short; the last three invoices against the customer's usual; the share of past invoices paid in parts; the share of this invoice already paid; invoice size against the customer's median (log ratio); seasonal lateness, the customer's late share for invoices due in the same quarter minus their overall late share; history length; and the calendar month.
- **Model.** L2-regularized logistic regression fitted by Newton's method (IRLS) in plain Python, on the earliest 80% of training rows by date. Platt scaling, a one-feature logistic fit on the model's log-odds, is fitted on the latest 20%, which the weights never saw.
- **Explanations.** Each reason is `Platt slope x weight x standardized feature value`, in log-odds against an average training row. The base term plus all contributions equals the score's log-odds exactly (tested to 1e-9). The report and `score` show the top three, labelled as raising or lowering the chance of payment.
- **Worklist.** Open invoices are ranked by expected shortfall, `open balance x (1 - P(paid in 30 days))`, so large invoices that are unlikely to be paid come first.

## Evaluation

Synthetic data only, and one author wrote both the generator and the model. The model is being tested on patterns its author put there, so treat this as a check that the pipeline is sound and honest about time, not as evidence of accuracy on real customers. Full output: [eval/results.md](eval/results.md).

Split: train on snapshots whose 30-day outcome was known by 2026-05-31 (881 rows), test on snapshots observed after it (272 rows).

| Model | AUC | Brier | ECE |
|---|---:|---:|---:|
| Propensity model (logistic + Platt, this repo) | 0.778 | 0.183 | 0.103 |
| Same model before Platt scaling | 0.778 | 0.186 | 0.092 |
| Naive baseline: "last invoice was late" | 0.573 | 0.241 | 0.005 |
| Constant base rate from training | 0.500 | 0.250 | 0.012 |
| scikit-learn LogisticRegression (C=1, same features) | 0.794 | 0.182 | 0.095 |
| scikit-learn HistGradientBoosting (same features) | 0.760 | 0.217 | 0.172 |

Across five other generator seeds the model's AUC is 0.791 (std 0.035) against 0.605 (std 0.020) for the naive baseline.

What this does and does not show:

- The model ranks invoices much better than the "last invoice was late" rule, and its Brier score is lower than both baselines.
- Calibration on the test window is only moderate. ECE is about 0.10: the model overstates the chance of payment in the lowest bins (predicted 9 to 13%, observed 0%) and in the top bin (95% vs 76%), and understates it between 20% and 50% (see the calibration table in `eval/results.md`). The naive baseline has a lower ECE only because it predicts two or three rates close to the base rate. Platt scaling did not improve ECE on this split.
- scikit-learn's logistic regression on the same features scores slightly higher, mostly because it trains on all of the training rows, while this model holds back the latest 20% for calibration. Gradient boosting did worse on this small, mostly linear synthetic problem.
- `avg_days_late` gets a small positive weight next to a large negative one for `late_share`. The two are correlated, so read the weights together, not one at a time.
- AUC is written by hand (`stats.auc`, rank-sum with ties counted half) and tested against a brute-force pairwise count.

## Dunning

Rules live in TOML (`examples/dunning.example.toml`, the same as the built-in default):

```toml
[[stage]]
key = "overdue_7"
name = "First overdue reminder"
offset_days = 7            # days after the due date; negative means before it
template = "overdue_first" # src/ar_aging/templates/overdue_first.txt, or your own [templates] dir

[escalation]
min_balance = 2500.00      # escalating stages flag a call only when the customer owes at least this
action = "Owner phones the customer's accounts payable contact and records the outcome."

[hold]
customers = []             # never draft for these
invoices = []
disputed = true            # hold every disputed invoice
min_balance = 10.00
```

The default stages are a courtesy reminder 5 days before the due date, then reminders at +7, +21 and +45 days (the last one with a phone call), and a final notice at +60.

For each customer, `dunning` writes one draft at the most advanced stage any of their open invoices has reached, listing all of those invoices. Templates use `string.Template` (`$customer`, `$invoice_lines`, `$total`, `$oldest_due`, `$reply_by` and so on), and the first line of each template is its subject. The tone stays polite and factual; the final notice says the account may be reviewed and new orders on credit paused, and asks the customer to talk. A sample is in `examples/draft.sample.txt`. Each draft starts with a `DRAFT - NOT SENT` header block to delete before sending.

Output: `drafts/*.txt`, `schedule.csv`, `hold.csv`, `NOTICE.txt` (the disclaimer above), and `followups.ics`, all-day events for each stage that falls due in the next 45 days plus a "review and send" item for today. The ICS uses CRLF line endings and folds lines at 75 octets, and a test checks both.

## Development

```bash
pip install -e ".[dev]"
python -m ruff check .
python -m pytest -q
```

The tests cover payment application (partials, overpayments, credit memos, references, disputes), bucket edges, the reconcile invariant as a property test, DSO and CEI against hand-computed examples, AUC against a brute-force count, determinism of the generator, model, ICS and report, template rendering, ICS validity, and CSV detection including the QuickBooks-shaped layouts. CI runs ruff and pytest on Ubuntu and Windows with Python 3.11 and 3.14.

## Limits

- **Synthetic training data.** The score has only been trained and tested on generated history. Real customers are messier, and a real ledger may need more history before the per-customer features mean much.
- **Single currency.** Amounts are summed as one currency, with no exchange rates.
- **QuickBooks-shaped layouts are approximate.** They follow public descriptions of the reports, not real exports.
- **Unapplied credits stay unapplied.** The tool does not decide which invoice an unreferenced overpayment should go to later; you do that in your books.
- **Disputes come from a flag.** An invoice is treated as disputed if its export says so; the tool does not detect disputes.
- **Not legal or accounting advice.** The drafts are a starting point. Collection rules vary by place and situation.

## Related projects

- [ap-match](https://github.com/chasebuilds/ap-match): accounts payable side, three-way match, duplicate invoices and vendor checks.
- [cash-forecast](https://github.com/chasebuilds/cash-forecast): 13-week direct cash flow forecast

## License

MIT, see [LICENSE](LICENSE).
