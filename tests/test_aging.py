import random
from datetime import date, timedelta

import pytest
from conftest import credit, inv, pay

from ar_aging.aging import Buckets, age
from ar_aging.core import CREDIT, PAYMENT, Book, Invoice, Txn


@pytest.mark.parametrize("days,label", [(-10, "current"), (0, "current"), (1, "1-30"), (30, "1-30"), (31, "31-60"),
                                        (60, "31-60"), (61, "61-90"), (90, "61-90"), (91, "90+"), (400, "90+")])
def test_default_bucket_edges(days, label):
    assert Buckets().label(days) == label


def test_exact_day_edges_through_age():
    as_of = date(2026, 6, 30)
    invoices = [Invoice(f"I{d}", "A", as_of - timedelta(days=d + 30), as_of - timedelta(days=d), 100)
                for d in (0, 1, 30, 31, 60, 61, 90, 91)]
    r = age(Book(invoices, [], as_of))
    got = {ln.invoice_id: ln.bucket for ln in r.lines}
    assert got == {"I0": "current", "I1": "1-30", "I30": "1-30", "I31": "31-60", "I60": "31-60", "I61": "61-90",
                   "I90": "61-90", "I91": "90+"}
    assert r.by_customer["A"]["current"] == 100 and r.by_customer["A"]["90+"] == 100


def test_custom_buckets_and_labels():
    b = Buckets.parse("15, 45")
    assert b.labels == ["current", "1-15", "16-45", "45+"]
    assert b.label(15) == "1-15" and b.label(16) == "16-45" and b.label(46) == "45+"
    for bad in ("0,30", "30,30", "60,30", ""):
        with pytest.raises(ValueError):
            Buckets.parse(bad)


def test_invoice_date_basis():
    as_of = date(2026, 6, 30)
    b = Book([inv("I1", "A", "2026-05-30", "2026-07-30", 100)], [], as_of)
    assert age(b, basis="due").lines[0].bucket == "current"
    assert age(b, basis="invoice").lines[0].bucket == "31-60"
    with pytest.raises(ValueError):
        age(b, basis="ship")


def test_per_customer_and_totals_with_unapplied():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000), inv("J1", "B", "2026-05-01", "2026-05-31", 4000)],
             [pay("P1", "A", "2026-02-01", 2500), pay("P2", "B", "2026-05-02", 5000)], date(2026, 6, 30))
    r = age(b)
    assert r.by_customer["A"]["90+"] == 7500 and r.by_customer["A"]["total"] == 7500
    assert r.by_customer["B"]["unapplied"] == -1000 and r.by_customer["B"]["total"] == -1000
    assert r.totals["total"] == 6500
    assert r.reconcile["ok"] and r.reconcile["expected_open"] == 6500


def _random_book(rng: random.Random) -> Book:
    start = date(2025, 1, 1)
    customers = ["A", "B", "C"]
    invoices = []
    for i in range(rng.randint(0, 25)):
        d = start + timedelta(days=rng.randint(0, 300))
        invoices.append(Invoice(f"I{i}", rng.choice(customers), d, d + timedelta(days=rng.choice([0, 15, 30, 60])),
                                rng.randint(1, 500000), rng.random() < 0.1))
    txns = []
    ids = [i.id for i in invoices] + ["NOPE"]
    for k in range(rng.randint(0, 30)):
        refs = tuple(rng.sample(ids, min(len(ids), rng.randint(0, 2)))) if rng.random() < 0.6 else ()
        txns.append(Txn(f"T{k}", rng.choice(customers), start + timedelta(days=rng.randint(0, 330)),
                        rng.randint(1, 600000), CREDIT if rng.random() < 0.2 else PAYMENT, refs, rng.random() < 0.9))
    return Book(invoices, txns, start + timedelta(days=rng.randint(0, 360)))


@pytest.mark.parametrize("seed", range(300))
def test_reconcile_invariant_property(seed):
    """For any mix of invoices, payments, credits, bad references and dates: aging total == open balance ==
    invoices - payments - credits, balances never go negative and no money is created or lost."""
    rng = random.Random(seed)
    b = _random_book(rng)
    r = age(b, buckets=Buckets(tuple(sorted(rng.sample(range(1, 200), rng.randint(1, 5))))),
            basis=rng.choice(["due", "invoice"]))
    rec = r.reconcile
    assert rec["ok"], rec
    t = b.totals()
    assert r.totals["total"] == t["invoiced"] - t["payments"] - t["credits"]
    for i in b.invoices:
        assert 0 <= b.balance(i.id) <= i.amount
    applied = {}
    for a in b.applications:
        applied[a.txn_id] = applied.get(a.txn_id, 0) + a.amount
        assert a.amount > 0 and b.by_id[a.invoice_id].customer == a.customer
    for tx in b.txns:
        assert applied.get(tx.id, 0) + b.unapplied.get(tx.id, 0) == tx.amount
    assert sum(r.by_customer[c][lab] for c in r.by_customer for lab in r.labels) == rec["open_invoice_balance"]


def test_credit_memo_counts_in_reconcile():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000)], [credit("C1", "A", "2026-01-05", 9000)],
             date(2026, 2, 1))
    rec = age(b).reconcile
    assert rec["credits"] == 9000 and rec["aging_total"] == 1000 and rec["ok"]
