from datetime import date

import pytest
from conftest import inv, pay

from ar_aging.core import Book
from ar_aging.metrics import cei, days_to_pay, dso_countback, dso_standard, monthly_trend


@pytest.fixture
def book():
    # Hand example. Sales: Jan 1,000  Feb 2,000  Mar 3,000.
    # A is paid in full on Feb 1; B is part paid (500) on Mar 25.
    invoices = [inv("A", "X", "2026-01-10", "2026-02-09", 100000), inv("B", "X", "2026-02-15", "2026-03-17", 200000),
                inv("C", "Y", "2026-03-20", "2026-04-19", 300000)]
    txns = [pay("P1", "X", "2026-02-01", 100000, ["A"]), pay("P2", "X", "2026-03-25", 50000, ["B"])]
    return Book(invoices, txns, date(2026, 3, 31))


def test_dso_standard_hand_computed(book):
    # A/R at Mar 31 = 1,500 (B) + 3,000 (C) = 4,500. Sales Jan 1 - Mar 31 = 6,000. 4,500 / 6,000 * 90 = 67.5
    r = dso_standard(book, date(2026, 3, 31), 90)
    assert r["ar"] == 450000 and r["sales"] == 600000 and r["start"] == date(2026, 1, 1)
    assert r["dso"] == pytest.approx(67.5)


def test_dso_countback_hand_computed(book):
    # March: 4,500 >= 3,000 sales, so all 31 days, 1,500 left. Feb: 1,500 < 2,000, so 28 * 0.75 = 21. Total 52.
    r = dso_countback(book, date(2026, 3, 31))
    assert r["dso"] == pytest.approx(52.0)
    assert [s["month"] for s in r["steps"]] == ["2026-03", "2026-02"]
    assert r["steps"][1]["fraction"] == pytest.approx(0.75)


def test_dso_countback_partial_current_month(book):
    # At Mar 20 A/R = 2,000 (B) + 3,000 (C). March 1-20 sales 3,000 (20 days), Feb 2,000 fully used (28 days) = 48
    r = dso_countback(book, date(2026, 3, 20))
    assert r["dso"] == pytest.approx(48.0)


def test_cei_hand_computed(book):
    # Begin A/R (Feb 28) 2,000; March sales 3,000; end A/R 4,500; end current A/R (due >= Mar 31) 3,000.
    # CEI = (2,000 + 3,000 - 4,500) / (2,000 + 3,000 - 3,000) = 500 / 2,000 = 25%
    r = cei(book, date(2026, 3, 1), date(2026, 3, 31))
    assert (r["begin_ar"], r["sales"], r["end_ar"], r["end_current"]) == (200000, 300000, 450000, 300000)
    assert r["cei"] == pytest.approx(25.0)


def test_cei_perfect_collection():
    b = Book([inv("A", "X", "2026-03-01", "2026-03-15", 1000)], [pay("P", "X", "2026-03-10", 1000)], date(2026, 3, 31))
    assert cei(b, date(2026, 3, 1), date(2026, 3, 31))["cei"] == pytest.approx(100.0)


def test_days_to_pay(book):
    d = days_to_pay(book)
    assert d["X"]["paid"] == 1 and d["X"]["open"] == 1
    assert d["X"]["avg_days_to_pay"] == 22 and d["X"]["avg_days_late"] == -8 and d["X"]["share_late"] == 0
    assert d["Y"]["paid"] == 0 and d["Y"]["avg_days_to_pay"] is None


def test_no_sales_gives_none():
    b = Book([inv("A", "X", "2025-01-01", "2025-01-31", 1000)], [], date(2026, 3, 31))
    assert dso_standard(b, date(2026, 3, 31))["dso"] is None


def test_monthly_trend_shape(demo):
    _, b = demo
    t = monthly_trend(b, b.as_of, 6)
    assert [r["month"] for r in t] == ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
    assert t[-1]["end"] == b.as_of and all(0 <= r["past_due_share"] <= 1 for r in t)
