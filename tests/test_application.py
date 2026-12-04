from datetime import date

import pytest
from conftest import credit, inv, pay

from ar_aging.core import Book, fmt_money, to_cents


def test_fifo_oldest_due_first_and_partial():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000), inv("I2", "A", "2026-01-05", "2026-01-20", 5000)],
             [pay("P1", "A", "2026-02-10", 7000)], date(2026, 3, 1))
    # I2 is due first, so it is paid in full and I1 gets the rest
    assert b.balance("I2") == 0
    assert b.balance("I1") == 8000
    assert b.paid_date("I2") == date(2026, 2, 10)
    assert b.paid_date("I1") is None


def test_reference_wins_over_fifo():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000), inv("I2", "A", "2026-01-05", "2026-02-04", 5000)],
             [pay("P1", "A", "2026-02-10", 5000, refs=["I2"])], date(2026, 3, 1))
    assert b.balance("I2") == 0 and b.balance("I1") == 10000


def test_reference_remainder_flows_fifo():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000), inv("I2", "A", "2026-01-05", "2026-02-04", 5000)],
             [pay("P1", "A", "2026-02-10", 8000, refs=["I2"])], date(2026, 3, 1))
    assert b.balance("I2") == 0 and b.balance("I1") == 7000


def test_overpayment_becomes_unapplied_credit():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000)], [pay("P1", "A", "2026-01-20", 12500)],
             date(2026, 3, 1))
    assert b.balance("I1") == 0
    assert b.unapplied == {"P1": 2500}
    assert b.unapplied_by_customer() == {"A": 2500}


def test_unapplied_credit_is_not_spent_on_later_invoices():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000), inv("I2", "A", "2026-02-01", "2026-03-03", 3000)],
             [pay("P1", "A", "2026-01-20", 12500)], date(2026, 3, 1))
    assert b.balance("I2") == 3000 and b.unapplied_by_customer() == {"A": 2500}


def test_credit_memo_by_reference_and_fifo():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000), inv("I2", "A", "2026-01-02", "2026-02-01", 4000)],
             [credit("C1", "A", "2026-01-10", 1500, refs=["I2"]), credit("C2", "A", "2026-01-11", 1000)],
             date(2026, 3, 1))
    assert b.balance("I2") == 2500
    assert b.balance("I1") == 9000
    assert b.totals()["credits"] == 2500


def test_payment_before_invoice_date_is_unapplied():
    b = Book([inv("I1", "A", "2026-02-01", "2026-03-03", 10000)], [pay("P1", "A", "2026-01-15", 10000, refs=["I1"])],
             date(2026, 3, 1))
    assert b.balance("I1") == 10000 and b.unapplied == {"P1": 10000}
    assert any("not an invoice issued" in w for w in b.warnings)


def test_same_day_invoice_then_payment():
    b = Book([inv("I1", "A", "2026-02-01", "2026-03-03", 10000)], [pay("P1", "A", "2026-02-01", 10000)],
             date(2026, 3, 1))
    assert b.balance("I1") == 0


def test_reference_to_other_customer_is_ignored_and_warned():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000), inv("J1", "B", "2026-01-01", "2026-01-31", 500)],
             [pay("P1", "B", "2026-01-20", 500, refs=["I1"])], date(2026, 3, 1))
    assert b.balance("I1") == 10000 and b.balance("J1") == 0
    assert any("belongs to" in w for w in b.warnings)


def test_disputed_invoice_skipped_by_fifo_but_paid_by_reference():
    invoices = [inv("I1", "A", "2026-01-01", "2026-01-31", 10000, disputed=True),
                inv("I2", "A", "2026-01-05", "2026-02-04", 5000)]
    b = Book(invoices, [pay("P1", "A", "2026-02-10", 5000)], date(2026, 3, 1))
    assert b.balance("I1") == 10000 and b.balance("I2") == 0
    b = Book(invoices, [pay("P1", "A", "2026-02-10", 4000, refs=["I1"])], date(2026, 3, 1))
    assert b.balance("I1") == 6000


def test_auto_apply_false_keeps_money_unapplied():
    b = Book([inv("I1", "A", "2026-01-01", "2026-01-31", 10000)],
             [pay("P1", "A", "2026-01-20", 3000, auto_apply=False)], date(2026, 3, 1))
    assert b.balance("I1") == 10000 and b.unapplied == {"P1": 3000}


def test_as_of_excludes_later_events_and_balance_history():
    invoices = [inv("I1", "A", "2026-01-01", "2026-01-31", 10000)]
    txns = [pay("P1", "A", "2026-02-10", 4000), pay("P2", "A", "2026-03-10", 6000)]
    b = Book(invoices, txns, date(2026, 3, 1))
    assert b.balance("I1") == 6000
    full = Book(invoices, txns, date(2026, 4, 1))
    assert full.balance("I1", date(2026, 2, 9)) == 10000
    assert full.balance("I1", date(2026, 2, 10)) == 6000
    assert full.paid_date("I1") == date(2026, 3, 10)


def test_validation():
    with pytest.raises(ValueError, match="duplicate"):
        Book([inv("I1", "A", "2026-01-01", "2026-01-31", 1), inv("I1", "A", "2026-01-02", "2026-01-31", 1)], [])
    with pytest.raises(ValueError, match="positive"):
        Book([], [pay("P1", "A", "2026-01-01", 0)])


@pytest.mark.parametrize("text,cents", [("1,234.56", 123456), ("$12", 1200), ("(5.00)", -500), ("-3", -300),
                                        ("7.005", 701), ("0.1", 10), ("12-", -1200)])
def test_to_cents(text, cents):
    assert to_cents(text) == cents


def test_fmt_money():
    assert fmt_money(-123456) == "-1234.56" and fmt_money(5) == "0.05"
