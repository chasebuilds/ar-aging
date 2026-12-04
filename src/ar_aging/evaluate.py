"""Time-split evaluation of the payment-propensity score on synthetic history.

Train on snapshots whose 30-day outcome was known by the cutoff; test on snapshots observed after it.
Compared with a constant base rate, the naive "was the last invoice late" rule, and scikit-learn
models on the same features when scikit-learn is installed.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from statistics import mean, pstdev

from .core import Book
from .metrics import add_months, month_end
from .score import History, Snapshot, fit, snapshots
from .stats import auc, brier, calibration_table, ece, sigmoid
from .synth import generate


def _metrics(y: list[int], p: list[float]) -> dict:
    return {"auc": auc(y, p), "brier": brier(y, p), "ece": ece(y, p)}


def baseline_last_late(train: list[Snapshot], test: list[Snapshot]) -> list[float]:
    """P(paid in 30 days) looked up from the training rate for last-late = yes / no / no history."""
    rate = {}
    for key in (0, 1, None):
        ys = [s.y for s in train if s.last_late == key]
        rate[key] = mean(ys) if ys else mean(s.y for s in train)
    return [rate[s.last_late] for s in test]


def sklearn_models(train: list[Snapshot], test: list[Snapshot], names: list[str], means, sds) -> dict:
    try:
        from sklearn.ensemble import HistGradientBoostingClassifier
        from sklearn.linear_model import LogisticRegression
    except ImportError:
        return {}

    def z(rows):
        return [[(r.x[n] - m) / s for n, m, s in zip(names, means, sds, strict=True)] for r in rows]

    xtr, ytr, xte = z(train), [r.y for r in train], z(test)
    out = {}
    lr = LogisticRegression(C=1.0, max_iter=2000).fit(xtr, ytr)
    out["scikit-learn LogisticRegression (C=1, same features)"] = [float(p) for p in lr.predict_proba(xte)[:, 1]]
    gb = HistGradientBoostingClassifier(random_state=0, max_iter=200, learning_rate=0.05).fit(xtr, ytr)
    out["scikit-learn HistGradientBoosting (same features)"] = [float(p) for p in gb.predict_proba(xte)[:, 1]]
    return out


def run(seed: int = 7, as_of: date = date(2026, 11, 30), test_months: int = 6, with_sklearn: bool = True) -> dict:
    ds = generate(seed=seed, as_of=as_of)
    book = Book(ds.invoices, ds.txns, as_of)
    hist = History(book)
    y, m = add_months(as_of, -test_months)
    cutoff = month_end(y, m)
    train = snapshots(book, hist, label_by=cutoff)
    test = snapshots(book, hist, obs_from=cutoff + timedelta(days=1), label_by=as_of)
    model = fit(train)
    yt = [s.y for s in test]
    p_model = [model.proba(s.x) for s in test]
    p_raw = [sigmoid(model.raw_logit(s.x)) for s in test]
    base = mean(s.y for s in train)
    rows = {
        "Propensity model (logistic + Platt, this repo)": p_model,
        "Same model before Platt scaling": p_raw,
        'Naive baseline: "last invoice was late"': baseline_last_late(train, test),
        "Constant base rate from training": [base] * len(test),
    }
    sk = sklearn_models(train, test, model.names, model.means, model.sds) if with_sklearn else {}
    rows.update(sk)
    results = {}
    for name, p in rows.items():
        r = _metrics(yt, p)
        if name.startswith("Constant"):
            r["auc"] = 0.5
        results[name] = r
    return {
        "seed": seed, "as_of": as_of, "cutoff": cutoff, "n_train": len(train), "n_test": len(test),
        "train_pos": base, "test_pos": mean(yt), "results": results, "sklearn_ran": bool(sk),
        "calibration": calibration_table(yt, p_model), "model": model,
        "n_invoices": len(book.invoices), "n_customers": len(book.customers()),
    }


def seed_sweep(seeds: list[int], as_of: date = date(2026, 11, 30)) -> dict[str, tuple[float, float]]:
    aucs: dict[str, list[float]] = {}
    for s in seeds:
        r = run(seed=s, as_of=as_of, with_sklearn=False)
        for k in ("Propensity model (logistic + Platt, this repo)", 'Naive baseline: "last invoice was late"'):
            aucs.setdefault(k, []).append(r["results"][k]["auc"])
    return {k: (mean(v), pstdev(v)) for k, v in aucs.items()}


def to_markdown(r: dict, sweep: dict | None = None) -> str:
    L = ["# Evaluation: payment-propensity score", "",
         "Synthetic data. One author wrote both the data generator and the model, so the model is being tested "
         "on patterns its author put there. Treat these numbers as a check that the pipeline works and is honest "
         "about time, not as evidence of accuracy on real customers.", "",
         "## Setup", "",
         f"- Data: `ar-aging generate --seed {r['seed']}`, {r['n_customers']} fictional customers, "
         f"{r['n_invoices']} invoices, as of {r['as_of']}.",
         "- Target: an open invoice, observed on a date t (issue date, due date, or 30/60/90 days past due), is "
         "paid in full by t + 30 days.",
         f"- Time split: train on snapshots whose outcome was known by {r['cutoff']} "
         f"({r['n_train']} rows, {r['train_pos']:.0%} positive); test on snapshots observed after it "
         f"({r['n_test']} rows, {r['test_pos']:.0%} positive).",
         "- Calibration: Platt scaling fitted on the latest 20% of the training rows, which the weights did not see.",
         "- AUC is computed in `stats.auc` (rank-sum, ties counted half) and checked in tests against a brute-force "
         "pairwise count.", "",
         "## Results on the test window", "",
         "| Model | AUC | Brier | ECE |", "|---|---:|---:|---:|"]
    for name, m in r["results"].items():
        L.append(f"| {name} | {m['auc']:.3f} | {m['brier']:.3f} | {m['ece']:.3f} |")
    L += ["", "Lower Brier and ECE are better. ECE is the count-weighted gap between predicted and observed rates "
          "over ten equal-width bins."]
    if not r["sklearn_ran"]:
        L += ["", "scikit-learn was not installed, so the scikit-learn comparison was not run."]
    L += ["", "## Calibration table (propensity model, test window)", "",
          "| Predicted range | Rows | Mean predicted | Observed |", "|---|---:|---:|---:|"]
    for c in r["calibration"]:
        L.append(f"| {c['lo']:.1f} to {c['hi']:.1f} | {c['n']} | {c['mean_pred']:.2f} | {c['observed']:.2f} |")
    if sweep:
        L += ["", "## Stability across generator seeds", "",
              "Same split, five different synthetic histories (scikit-learn not run here).", "",
              "| Model | Mean AUC | Std dev |", "|---|---:|---:|"]
        for k, (mu, sd) in sweep.items():
            L.append(f"| {k} | {mu:.3f} | {sd:.3f} |")
    model = r["model"]
    L += ["", "## Learned weights (standardised features, before Platt scaling)", "",
          "| Feature | Weight |", "|---|---:|"]
    for n, w in sorted(zip(model.names, model.weights[1:], strict=True), key=lambda t: -abs(t[1])):
        L.append(f"| {n} | {w:+.3f} |")
    L += ["", "Positive weights raise the chance of payment within 30 days.", "",
          "Reproduce with `ar-aging eval --out eval/results.md`.", ""]
    return "\n".join(L)


def write(path: Path, seed: int = 7, sweep_seeds: tuple[int, ...] = (1, 2, 3, 4, 5)) -> dict:
    r = run(seed=seed)
    sweep = seed_sweep(list(sweep_seeds)) if sweep_seeds else None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_markdown(r, sweep), encoding="utf-8", newline="\n")
    r["sweep"] = sweep
    return r
