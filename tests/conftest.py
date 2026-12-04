from datetime import date

import pytest

from ar_aging.core import CREDIT, PAYMENT, Invoice, Txn


def inv(id, cust, d, due, amount, disputed=False):
    return Invoice(id, cust, date.fromisoformat(d), date.fromisoformat(due), amount, disputed)


def pay(id, cust, d, amount, refs=(), kind=PAYMENT, auto_apply=True):
    return Txn(id, cust, date.fromisoformat(d), amount, kind, tuple(refs), auto_apply)


def credit(id, cust, d, amount, refs=()):
    return Txn(id, cust, date.fromisoformat(d), amount, CREDIT, tuple(refs))


@pytest.fixture(scope="session")
def demo():
    from ar_aging.core import Book
    from ar_aging.synth import generate

    ds = generate(seed=7)
    return ds, Book(ds.invoices, ds.txns, ds.as_of)
