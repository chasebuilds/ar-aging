"""Aging buckets, per-customer aging and the reconcile check."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .core import Book

BASES = ("due", "invoice")


@dataclass(frozen=True)
class Buckets:
    """Upper edges of each past-due bucket. (30, 60, 90) gives current, 1-30, 31-60, 61-90, 90+.

    `current` holds days <= 0 (not yet due, or due today). A bucket labelled "a-b" holds a <= days <= b.
    The last bucket, labelled "N+", holds every day count above N (so "90+" starts at 91).
    """

    edges: tuple[int, ...] = (30, 60, 90)

    def __post_init__(self):
        if not self.edges or any(e <= 0 for e in self.edges) or list(self.edges) != sorted(set(self.edges)):
            raise ValueError("bucket edges must be positive and strictly increasing, e.g. 30,60,90")

    @classmethod
    def parse(cls, text: str) -> Buckets:
        return cls(tuple(int(x) for x in text.replace(" ", "").split(",") if x))

    @property
    def labels(self) -> list[str]:
        out, lo = ["current"], 1
        for e in self.edges:
            out.append(f"{lo}-{e}")
            lo = e + 1
        out.append(f"{self.edges[-1]}+")
        return out

    def index(self, days: int) -> int:
        if days <= 0:
            return 0
        for i, e in enumerate(self.edges):
            if days <= e:
                return i + 1
        return len(self.edges) + 1

    def label(self, days: int) -> str:
        return self.labels[self.index(days)]


@dataclass
class AgingLine:
    invoice_id: str
    customer: str
    invoice_date: date
    due_date: date
    days: int
    bucket: str
    amount: int
    open: int
    disputed: bool


@dataclass
class AgingReport:
    as_of: date
    basis: str
    labels: list[str]
    lines: list[AgingLine]
    by_customer: dict[str, dict[str, int]]  # customer -> bucket label -> cents, plus "unapplied" and "total"
    totals: dict[str, int]
    reconcile: dict = field(default_factory=dict)


def age(book: Book, as_of: date | None = None, basis: str = "due", buckets: Buckets | None = None) -> AgingReport:
    if basis not in BASES:
        raise ValueError(f"basis must be one of {BASES}")
    as_of = as_of or book.as_of
    buckets = buckets or Buckets()
    labels = buckets.labels
    lines: list[AgingLine] = []
    for inv, bal in book.open_invoices(as_of):
        anchor = inv.due if basis == "due" else inv.date
        days = (as_of - anchor).days
        lines.append(AgingLine(inv.id, inv.customer, inv.date, inv.due, days, buckets.label(days), inv.amount, bal,
                               inv.disputed))
    unapplied = book.unapplied_by_customer(as_of)
    customers = sorted({ln.customer for ln in lines} | set(unapplied))
    by_customer: dict[str, dict[str, int]] = {}
    for c in customers:
        row = {lab: 0 for lab in labels}
        for ln in lines:
            if ln.customer == c:
                row[ln.bucket] += ln.open
        row["unapplied"] = -unapplied.get(c, 0)
        row["total"] = sum(row[lab] for lab in labels) + row["unapplied"]
        by_customer[c] = row
    totals = {k: sum(r[k] for r in by_customer.values()) for k in [*labels, "unapplied", "total"]}
    if not by_customer:
        totals = {k: 0 for k in [*labels, "unapplied", "total"]}
    t = book.totals(as_of)
    rec = {
        "invoiced": t["invoiced"],
        "payments": t["payments"],
        "credits": t["credits"],
        "expected_open": t["net"],
        "open_invoice_balance": sum(ln.open for ln in lines),
        "unapplied_credit": -totals["unapplied"],
        "aging_total": totals["total"],
    }
    rec["ok"] = rec["aging_total"] == rec["expected_open"] == rec["open_invoice_balance"] - rec["unapplied_credit"]
    rec["difference"] = rec["aging_total"] - rec["expected_open"]
    return AgingReport(as_of, basis, labels, lines, by_customer, totals, rec)
