"""Synthetic history for a fictional small business. Every name is invented from generic words.

Each customer follows one payment behavior:
  prompt         pays around the due date, sometimes without quoting an invoice number
  slow           pays about three weeks late
  partial        often pays in two installments
  seasonal       pays on time most of the year, very late in January to March
  deteriorating  starts on time and drifts later month by month
  disputes       disputes some invoices, settles them with a credit memo and a late payment
"""

from __future__ import annotations

import csv
import json
import math
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .aging import Buckets
from .core import CREDIT, PAYMENT, Book, Invoice, Txn, fmt_money, to_cents
from .metrics import add_months

BUSINESS = "Example Supply Co."

CUSTOMERS: list[tuple[str, str, int, float, int]] = [
    # name, behavior, median invoice dollars, invoices per month, terms days
    ("Blue Harbor Bakery", "prompt", 420, 3.0, 30),
    ("Granite Ridge Builders", "slow", 5200, 2.0, 30),
    ("Maple Street Dental", "prompt", 900, 2.5, 30),
    ("Copper Kettle Cafe", "partial", 650, 3.0, 15),
    ("Summit Freight Lines", "deteriorating", 3100, 2.5, 30),
    ("Pine Valley Landscaping", "seasonal", 1800, 2.0, 30),
    ("Oak Lane Print Shop", "disputes", 1400, 2.5, 30),
    ("Harbor Light Marine", "slow", 2600, 1.5, 30),
    ("Silver Fern Studio", "prompt", 350, 2.0, 15),
    ("Red Brick Hardware", "deteriorating", 1200, 2.0, 30),
    ("Clearwater Cleaning", "seasonal", 700, 2.5, 30),
    ("Lakeside Florist", "partial", 480, 2.0, 30),
]


def slug(name: str) -> str:
    return "-".join("".join(ch for ch in w if ch.isalnum()) for w in name.lower().split())


def email_for(name: str) -> str:
    return f"{slug(name)}@example.com"


@dataclass
class Dataset:
    invoices: list[Invoice]
    txns: list[Txn]
    as_of: date
    profiles: dict[str, str]


def _poisson(rng: random.Random, lam: float) -> int:
    k, p, limit = 0, 1.0, math.exp(-lam)
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def _late_days(rng: random.Random, behavior: str, due: date, progress: float) -> int:
    if behavior == "prompt":
        d = rng.gauss(-3, 3)
    elif behavior == "slow":
        d = rng.gauss(22, 9)
    elif behavior == "partial":
        d = rng.gauss(6, 6)
    elif behavior == "deteriorating":
        d = rng.gauss(-2 + 60 * progress ** 1.5, 7)
        if progress > 0.75 and rng.random() < 0.35:  # starts letting some invoices stall
            d += rng.uniform(45, 90)
    elif behavior == "seasonal":
        d = rng.gauss(42, 12) if due.month in (1, 2, 3) else rng.gauss(1, 4)
    else:  # disputes, non-disputed invoices
        d = rng.gauss(9, 7)
    if rng.random() < 0.03:  # occasional long tail for anyone
        d += rng.uniform(30, 90)
    return int(round(d))


def generate(seed: int = 7, as_of: date = date(2026, 11, 30), months: int = 24) -> Dataset:
    rng = random.Random(seed)
    y, m = add_months(as_of, -(months - 1))
    start = date(y, m, 1)
    span = (as_of - start).days
    raw_inv: list[dict] = []
    raw_txn: list[dict] = []
    for name, behavior, med, rate, terms in CUSTOMERS:
        for k in range(months):
            yy, mm = add_months(start, k)
            first = date(yy, mm, 1)
            for _ in range(_poisson(rng, rate)):
                d = first + timedelta(days=rng.randrange(28))
                if d > as_of:
                    continue
                amount = max(2500, int(round(med * 100 * math.exp(rng.gauss(0, 0.45)))))
                raw_inv.append({"customer": name, "date": d, "due": d + timedelta(days=terms), "amount": amount,
                                "behavior": behavior, "disputed": behavior == "disputes" and rng.random() < 0.18})
    raw_inv.sort(key=lambda r: (r["date"], r["customer"], r["amount"]))
    invoices: list[Invoice] = []
    for n, r in enumerate(raw_inv, 1):
        inv = Invoice(f"INV-{10000 + n}", r["customer"], r["date"], r["due"], r["amount"], r["disputed"],
                      email_for(r["customer"]))
        invoices.append(inv)
        progress = (r["date"] - start).days / span
        behavior = r["behavior"]
        ref_prob = 0.6 if behavior == "prompt" else 0.95

        def pay(d: date, amt: int, kind: str = PAYMENT, inv: Invoice = inv, ref_prob: float = ref_prob) -> None:
            d = max(d, inv.date + timedelta(days=1))
            if d <= as_of and amt > 0:
                refs = (inv.id,) if kind == CREDIT or rng.random() < ref_prob else ()
                raw_txn.append({"customer": inv.customer, "date": d, "amount": amt, "kind": kind, "refs": refs})

        if inv.disputed:
            credit_day = inv.due + timedelta(days=rng.randint(30, 70))
            credit = int(inv.amount * rng.uniform(0.2, 0.4))
            pay(credit_day, credit, CREDIT)
            pay(credit_day + timedelta(days=rng.randint(5, 20)), inv.amount - credit)
            continue
        paid_on = inv.due + timedelta(days=_late_days(rng, behavior, inv.due, progress))
        if behavior == "partial" and rng.random() < 0.5:
            first_part = int(inv.amount * rng.uniform(0.4, 0.6))
            pay(paid_on, first_part)
            pay(paid_on + timedelta(days=rng.randint(20, 45)), inv.amount - first_part)
            continue
        extra = rng.randint(500, 5000) if behavior == "prompt" and rng.random() < 0.02 else 0
        pay(paid_on, inv.amount + extra)
    raw_txn.sort(key=lambda r: (r["date"], r["customer"], r["amount"]))
    txns = []
    for n, r in enumerate(raw_txn, 1):
        prefix = "CM" if r["kind"] == CREDIT else "PMT"
        txns.append(Txn(f"{prefix}-{20000 + n}", r["customer"], r["date"], r["amount"], r["kind"], r["refs"]))
    return Dataset(invoices, txns, as_of, {n: b for n, b, *_ in CUSTOMERS})


# ---- writers -----------------------------------------------------------------------------------

def write_generic(ds: Dataset, out: Path) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    inv_path, pay_path = out / "invoices.csv", out / "payments.csv"
    with inv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["invoice_id", "customer", "email", "invoice_date", "due_date", "amount", "disputed"])
        for i in ds.invoices:
            w.writerow([i.id, i.customer, i.email, i.date.isoformat(), i.due.isoformat(), fmt_money(i.amount),
                        "yes" if i.disputed else ""])
    with pay_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["txn_id", "customer", "date", "type", "amount", "reference"])
        for t in ds.txns:
            w.writerow([t.id, t.customer, t.date.isoformat(), "credit memo" if t.kind == CREDIT else "payment",
                        fmt_money(t.amount), ";".join(t.refs)])
    return inv_path, pay_path


def _qb_money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    c = abs(cents)
    return f"{sign}{c // 100:,}.{c % 100:02d}"


def _us(d: date) -> str:
    return d.strftime("%m/%d/%Y")


def write_qb_aging_detail(book: Book, path: Path, company: str = BUSINESS) -> Path:
    """A CSV shaped like an "A/R Aging Detail" export: a title block, then rows grouped by past-due
    section with subtotal lines. The layout is approximate, for testing the reader only."""
    as_of = book.as_of
    sections = ["Current", "1 - 30 days past due", "31 - 60 days past due", "61 - 90 days past due",
                "91 or more days past due"]
    b = Buckets()
    groups: dict[int, list[list[str]]] = {i: [] for i in range(5)}
    for inv, bal in book.open_invoices():
        groups[b.index((as_of - inv.due).days)].append(
            ["", _us(inv.date), "Invoice", inv.id, inv.customer, _us(inv.due), _qb_money(inv.amount), _qb_money(bal)])
    for tid, left in sorted(book.unapplied.items()):
        t = book.txn_by_id[tid]
        kind = "Credit Memo" if t.kind == CREDIT else "Payment"
        groups[0].append(["", _us(t.date), kind, t.id, t.customer, "", _qb_money(-t.amount), _qb_money(-left)])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([company])
        w.writerow(["A/R Aging Detail"])
        w.writerow([f"As of {as_of.strftime('%B')} {as_of.day}, {as_of.year}"])
        w.writerow([])
        w.writerow(["", "Date", "Transaction Type", "Num", "Customer", "Due Date", "Amount", "Open Balance"])
        grand = 0
        for i, title in enumerate(sections):
            rows = groups[i]
            if not rows:
                continue
            w.writerow([title])
            sub = 0
            for r in sorted(rows, key=lambda r: (r[4], r[3])):
                w.writerow(r)
                sub += to_cents(r[7])
            w.writerow([f"Total for {title}", "", "", "", "", "", "", _qb_money(sub)])
            grand += sub
        w.writerow(["TOTAL", "", "", "", "", "", "", _qb_money(grand)])
    return path


def write_qb_invoice_list(book: Book, path: Path, since: date | None = None) -> Path:
    """A CSV shaped like an "Invoice List" export: one row per invoice with its open balance."""
    since = since or (book.as_of - timedelta(days=180))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Date", "Num", "Customer", "Due Date", "Amount", "Open Balance", "Status"])
        for inv in book.invoices:
            if inv.date < since:
                continue
            bal = book.balance(inv.id)
            status = "Paid" if bal == 0 else ("Partial" if bal < inv.amount else "Open")
            w.writerow([_us(inv.date), inv.id, inv.customer, _us(inv.due), _qb_money(inv.amount), _qb_money(bal),
                        status])
    return path


def write_all(ds: Dataset, out: Path) -> dict[str, Path]:
    inv, pay = write_generic(ds, out)
    book = Book(ds.invoices, ds.txns, ds.as_of)
    paths = {"invoices": inv, "payments": pay,
             "qb_aging_detail": write_qb_aging_detail(book, out / "qb_aging_detail.csv"),
             "qb_invoice_list": write_qb_invoice_list(book, out / "qb_invoice_list.csv")}
    prof = out / "profiles.json"
    prof.write_text(json.dumps({"business": BUSINESS, "as_of": ds.as_of.isoformat(), "customers": ds.profiles},
                               indent=2) + "\n", encoding="utf-8")
    paths["profiles"] = prof
    return paths
