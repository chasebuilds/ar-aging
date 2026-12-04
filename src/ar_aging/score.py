"""Payment-propensity score: P(an open invoice is paid in full within 30 days).

A plain logistic regression on twelve hand-built features, then Platt scaling on a later slice of history
so the probabilities are calibrated on data the weights never saw. Every score is explained by its
feature contributions in log-odds, which add up exactly to the score's logit.

Training rows are snapshots: an invoice observed at a date t (its issue date, due date, and 30, 60 and
90 days past due) while it was still open. The label is whether it was fully paid by t + 30 days.
Features at t use only what was known at t: invoices already paid by t, applications dated by t.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from statistics import median

from .core import Book, Invoice
from .stats import fit_logistic, logit, sigmoid

HORIZON = 30
OBS_OFFSETS = (None, 0, 30, 60, 90)  # None = issue date, otherwise days after due date
SHRINK_K = 3.0
PRIOR_DAYS_LATE = 5.0
PRIOR_LATE_SHARE = 0.4
PRIOR_PARTIAL = 0.1

FEATURES: list[tuple[str, str]] = [
    ("days_to_due", "Days until due"),
    ("overdue_1_30", "Days overdue (first 30)"),
    ("overdue_31_plus", "Days overdue beyond 30"),
    ("avg_days_late", "Customer's average days late"),
    ("late_share", "Share of past invoices paid late"),
    ("recent_trend", "Recent invoices vs customer's usual"),
    ("partial_rate", "History of partial payments"),
    ("frac_paid", "Already partly paid"),
    ("size_ratio", "Invoice size vs customer's usual"),
    ("seasonal", "Lateness at this time of year"),
    ("history", "Length of payment history"),
    ("month_cos", "Calendar month (cosine)"),
]


def _quarter(d: date) -> int:
    return (d.month - 1) // 3


class History:
    """Per-customer lookups so each snapshot's features are computed from data dated on or before t."""

    def __init__(self, book: Book):
        self.book = book
        self.paid: dict[str, list[tuple[date, int, int]]] = {}  # customer -> (paid_date, days_late, due quarter)
        self.first_app: dict[str, list[date]] = {}
        self.first_partial: dict[str, list[date]] = {}
        self.amounts: dict[str, list[tuple[date, int]]] = {}
        self.paid_date: dict[str, date | None] = {}
        for inv in book.invoices:
            c = inv.customer
            pd = book.paid_date(inv.id)
            self.paid_date[inv.id] = pd
            if pd is not None:
                self.paid.setdefault(c, []).append((pd, (pd - inv.due).days, _quarter(inv.due)))
            self.amounts.setdefault(c, []).append((inv.date, inv.amount))
            apps = book.apps_by_invoice.get(inv.id, [])
            if apps:
                self.first_app.setdefault(c, []).append(apps[0].date)
                run = 0
                for a in apps:
                    run += a.amount
                    if run < inv.amount:
                        self.first_partial.setdefault(c, []).append(a.date)
                        break
        for d in (self.paid, self.first_app, self.first_partial, self.amounts):
            for v in d.values():
                v.sort()
        self._paid_dates = {c: [p[0] for p in v] for c, v in self.paid.items()}

    def features(self, inv: Invoice, t: date) -> dict[str, float]:
        c = inv.customer
        k = bisect.bisect_right(self._paid_dates.get(c, []), t)
        prior = self.paid.get(c, [])[:k]
        n = len(prior)
        lates = [dl for _, dl, _ in prior]
        avg_late = (sum(lates) + SHRINK_K * PRIOR_DAYS_LATE) / (n + SHRINK_K)
        n_late = sum(1 for x in lates if x > 0)
        late_share = (n_late + SHRINK_K * PRIOR_LATE_SHARE) / (n + SHRINK_K)
        trend = (sum(lates[-3:]) / 3 - sum(lates) / n) if n >= 4 else 0.0
        fa = bisect.bisect_right(self.first_app.get(c, []), t)
        fp = bisect.bisect_right(self.first_partial.get(c, []), t)
        partial_rate = (fp + SHRINK_K * PRIOR_PARTIAL) / (fa + SHRINK_K)
        prev = [a for d, a in self.amounts.get(c, []) if d < inv.date]
        size = math.log(inv.amount / median(prev)) if prev else 0.0
        q = _quarter(t)
        same_q = [dl for _, dl, dq in prior if dq == q]
        m = len(same_q)
        seasonal = 0.0
        if m and n:
            seasonal = (sum(1 for x in same_q if x > 0) / m - n_late / n) * m / (m + 4)
        return {
            # Days past due as three hinge pieces, so "a little late" and "stalled" can pull opposite ways.
            "days_to_due": float(min(60, max(0, (inv.due - t).days))),
            "overdue_1_30": float(min(30, max(0, (t - inv.due).days))),
            "overdue_31_plus": float(min(150, max(0, (t - inv.due).days - 30))),
            "avg_days_late": max(-30.0, min(120.0, avg_late)),
            "late_share": late_share,
            "recent_trend": max(-60.0, min(60.0, trend)),
            "partial_rate": partial_rate,
            "frac_paid": self.book.applied_by(inv.id, t) / inv.amount,
            "size_ratio": max(-3.0, min(3.0, size)),
            "seasonal": seasonal,
            "history": math.log1p(n),
            "month_cos": math.cos(2 * math.pi * (t.month - 1) / 12),
        }

    def last_late(self, customer: str, t: date) -> int | None:
        """Baseline signal: was the customer's most recently paid invoice (as of t) paid late?"""
        k = bisect.bisect_right(self._paid_dates.get(customer, []), t)
        if k == 0:
            return None
        return 1 if self.paid[customer][k - 1][1] > 0 else 0


@dataclass
class Snapshot:
    invoice_id: str
    customer: str
    t: date
    x: dict[str, float]
    y: int | None
    last_late: int | None


def snapshots(book: Book, hist: History, obs_from: date | None = None, obs_to: date | None = None,
              label_by: date | None = None) -> list[Snapshot]:
    """Every (invoice, observation date) with the invoice still open at t and obs_from <= t <= obs_to.

    The label needs t + 30 <= label_by (the date the history is known to), else the row is skipped.
    """
    label_by = label_by or book.as_of
    out = []
    for inv in book.invoices:
        seen = set()
        for off in OBS_OFFSETS:
            t = inv.date if off is None else inv.due + timedelta(days=off)
            if t in seen or t < inv.date:
                continue
            seen.add(t)
            if (obs_from and t < obs_from) or (obs_to and t > obs_to) or t + timedelta(days=HORIZON) > label_by:
                continue
            if book.balance(inv.id, t) <= 0:
                continue
            pd = hist.paid_date[inv.id]
            y = 1 if pd is not None and pd <= t + timedelta(days=HORIZON) else 0
            out.append(Snapshot(inv.id, inv.customer, t, hist.features(inv, t), y, hist.last_late(inv.customer, t)))
    out.sort(key=lambda s: (s.t, s.invoice_id))
    return out


@dataclass
class Model:
    names: list[str]
    means: list[float]
    sds: list[float]
    weights: list[float]  # intercept first
    platt_a: float = 1.0
    platt_b: float = 0.0
    meta: dict = field(default_factory=dict)

    def _z(self, x: dict[str, float]) -> list[float]:
        return [(x[n] - m) / s for n, m, s in zip(self.names, self.means, self.sds, strict=True)]

    def raw_logit(self, x: dict[str, float]) -> float:
        z = self._z(x)
        return self.weights[0] + sum(w * v for w, v in zip(self.weights[1:], z, strict=True))

    def proba(self, x: dict[str, float]) -> float:
        return sigmoid(self.platt_a * self.raw_logit(x) + self.platt_b)

    def explain(self, x: dict[str, float], top: int = 3) -> list[dict]:
        """Contributions in calibrated log-odds relative to an average training row. They sum, with the
        base term, to logit(proba(x))."""
        z = self._z(x)
        labels = dict(FEATURES)
        rows = [{"feature": n, "label": labels.get(n, n), "value": x[n],
                 "contribution": self.platt_a * w * v}
                for n, w, v in zip(self.names, self.weights[1:], z, strict=True)]
        rows.sort(key=lambda r: -abs(r["contribution"]))
        return rows[:top] if top else rows

    def base_logit(self) -> float:
        return self.platt_a * self.weights[0] + self.platt_b

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Model:
        return cls(**d)


def _standardise(rows: list[dict[str, float]], names: list[str]) -> tuple[list[float], list[float]]:
    means, sds = [], []
    for n in names:
        v = [r[n] for r in rows]
        m = sum(v) / len(v)
        sd = math.sqrt(sum((a - m) ** 2 for a in v) / len(v))
        means.append(m)
        sds.append(sd if sd > 1e-9 else 1.0)
    return means, sds


def fit(train: list[Snapshot], l2: float = 1.0, calib_frac: float = 0.2) -> Model:
    """Weights on the earlier (1 - calib_frac) of the rows by time, Platt scaling on the latest slice."""
    if len(train) < 20:
        raise ValueError(f"need at least 20 labelled snapshots to train, got {len(train)}")
    names = [n for n, _ in FEATURES]
    rows = sorted(train, key=lambda s: (s.t, s.invoice_id))
    cut = int(len(rows) * (1 - calib_frac))
    fit_rows, cal_rows = rows[:cut], rows[cut:]
    means, sds = _standardise([r.x for r in fit_rows], names)
    model = Model(names, means, sds, [0.0] * (len(names) + 1))
    xs = [model._z(r.x) for r in fit_rows]
    ys = [r.y for r in fit_rows]
    if len(set(ys)) < 2:
        raise ValueError("training rows contain only one class")
    model.weights = fit_logistic(xs, ys, l2=l2)
    cal_y = [r.y for r in cal_rows]
    if len(set(cal_y)) == 2:
        a_b = fit_logistic([[model.raw_logit(r.x)] for r in cal_rows], cal_y, l2=1e-6)
        model.platt_b, model.platt_a = a_b[0], a_b[1]
    model.meta = {"n_fit": len(fit_rows), "n_calibrate": len(cal_rows), "l2": l2,
                  "fit_from": str(fit_rows[0].t), "fit_to": str(fit_rows[-1].t),
                  "calibrate_to": str(cal_rows[-1].t) if cal_rows else None,
                  "positive_rate": sum(ys) / len(ys)}
    return model


def train_on_book(book: Book, cutoff: date | None = None, l2: float = 1.0) -> tuple[Model, History]:
    """Train on every snapshot whose 30-day outcome is known by `cutoff` (default: the book's as_of)."""
    hist = History(book)
    rows = snapshots(book, hist, label_by=cutoff or book.as_of)
    return fit(rows, l2=l2), hist


def describe(feature: str, value: float) -> str:
    if feature == "days_to_due":
        return f"due in {int(value)} days" if value > 0 else "already due"
    if feature == "overdue_1_30":
        return f"{int(value)} days past due" if value > 0 else "not past due"
    if feature == "overdue_31_plus":
        return f"{int(value) + 30} days past due" if value > 0 else "not past 30 days"
    if feature == "avg_days_late":
        return f"pays {value:+.0f} days vs due date on average"
    if feature == "late_share":
        return f"{value:.0%} of past invoices late"
    if feature == "recent_trend":
        return f"last 3 paid {value:+.0f} days vs usual"
    if feature == "partial_rate":
        return f"{value:.0%} of invoices paid in parts"
    if feature == "frac_paid":
        return f"{value:.0%} already paid"
    if feature == "size_ratio":
        return f"{math.exp(value):.1f}x usual invoice size"
    if feature == "seasonal":
        return f"late-share shift this quarter {value:+.0%}"
    if feature == "history":
        return f"{round(math.expm1(value))} paid invoices on record"
    if feature == "month_cos":
        return "time of year"
    return f"{value:.2f}"


def score_open(book: Book, model: Model, hist: History | None = None, as_of: date | None = None,
               top: int = 3) -> list[dict]:
    """Score every open invoice at as_of. Sorted by expected shortfall: balance * (1 - p), largest first."""
    as_of = as_of or book.as_of
    hist = hist or History(book)
    out = []
    for inv, bal in book.open_invoices(as_of):
        x = hist.features(inv, as_of)
        p = model.proba(x)
        reasons = [{**r, "text": describe(r["feature"], r["value"]),
                    "direction": "raises" if r["contribution"] > 0 else "lowers"} for r in model.explain(x, top)]
        out.append({
            "invoice_id": inv.id, "customer": inv.customer, "invoice_date": inv.date, "due_date": inv.due,
            "days_past_due": (as_of - inv.due).days, "open": bal, "amount": inv.amount, "disputed": inv.disputed,
            "p_paid_30d": p, "at_risk": bal * (1 - p), "reasons": reasons,
        })
    out.sort(key=lambda r: (-r["at_risk"], r["invoice_id"]))
    for i, r in enumerate(out, 1):
        r["rank"] = i
    return out


def check_explanation(model: Model, x: dict[str, float]) -> float:
    """Return |logit(p) - (base + sum of contributions)|; should be ~0."""
    total = model.base_logit() + sum(r["contribution"] for r in model.explain(x, top=0))
    return abs(logit(model.proba(x), eps=1e-12) - total)
