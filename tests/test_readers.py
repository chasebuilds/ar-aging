from datetime import date

import pytest

from ar_aging.aging import age
from ar_aging.core import CREDIT, Book
from ar_aging.readers import detect, detect_date_format, parse_mapping, read_file
from ar_aging.synth import generate, write_all


def write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_detect_generic_invoice_headers(tmp_path):
    p = write(tmp_path, "inv.csv", "Invoice #,Client Name,Issue Date,Due Date,Invoice Total,Email\n"
                                   "A-1,Blue Co,03/04/2026,04/03/2026,\"1,250.00\",blue@example.com\n")
    invs, txns, lay = read_file(p)
    assert lay.kind == "invoices"
    assert lay.columns == {"id": "Invoice #", "customer": "Client Name", "date": "Issue Date", "due": "Due Date",
                           "amount": "Invoice Total", "email": "Email"}
    assert lay.date_format == "%m/%d/%Y"
    assert invs[0].amount == 125000 and invs[0].date == date(2026, 3, 4) and not txns


def test_detect_payments_with_types_and_refs(tmp_path):
    p = write(tmp_path, "pay.csv", "Payment ID;Customer;Payment Date;Amount Received;Type;Applied To\n"
                                   "P1;Blue Co;2026-03-10;100.00;Payment;A-1|A-2\n"
                                   "C1;Blue Co;2026-03-11;(25.00);Credit Memo;\n")
    _, txns, lay = read_file(p)
    assert lay.kind == "payments"
    assert txns[0].refs == ("A-1", "A-2") and txns[0].amount == 10000
    assert txns[1].kind == CREDIT and txns[1].amount == 2500


def test_day_first_dates_detected():
    assert detect_date_format(["03/04/2026", "25/04/2026"]) == "%d/%m/%Y"
    assert detect_date_format(["2026-04-25"]) == "%Y-%m-%d"
    with pytest.raises(ValueError):
        detect_date_format(["someday"])


def test_mapping_override(tmp_path):
    p = write(tmp_path, "odd.csv", "Doc,Who,When,Payable By,Gross\nX1,Acme,2026-01-01,2026-01-31,10\n")
    with pytest.raises(ValueError, match="could not find"):
        read_file(p, kind="invoices")
    invs, _, lay = read_file(p, "id=Doc,customer=Who,date=When,due=Payable By,amount=4", kind="invoices")
    assert invs[0].id == "X1" and invs[0].amount == 1000 and lay.columns["amount"] == "Gross"
    with pytest.raises(ValueError):
        parse_mapping("idDoc")


def test_mixed_file_with_type_column(tmp_path):
    p = write(tmp_path, "mixed.csv", "Type,Number,Customer,Date,Due Date,Amount,Reference\n"
                                     "Invoice,I1,Acme,2026-01-01,2026-01-31,100.00,\n"
                                     "Payment,P1,Acme,2026-01-15,40.00,I1\n".replace(",40.00,I1", ",,40.00,I1"))
    invs, txns, _ = read_file(p)
    b = Book(invs, txns, date(2026, 2, 1))
    assert b.balance("I1") == 6000


def test_qb_shaped_layouts_round_trip(tmp_path):
    ds = generate(seed=3, months=12, as_of=date(2026, 6, 30))
    paths = write_all(ds, tmp_path)
    truth = age(Book(ds.invoices, ds.txns, ds.as_of))

    invs, txns, lay = read_file(paths["qb_aging_detail"])
    assert lay.kind == "qb_aging_detail" and lay.report_date == ds.as_of
    r = age(Book(invs, txns, lay.report_date))
    assert r.totals == truth.totals and r.reconcile["ok"]

    invs, txns, lay = read_file(paths["qb_invoice_list"])
    assert lay.kind == "qb_invoice_list"
    r = age(Book(invs, txns, ds.as_of))
    assert r.totals["total"] == truth.reconcile["open_invoice_balance"]  # an invoice list carries no unapplied credits


def test_generic_round_trip(tmp_path):
    ds = generate(seed=4, months=6, as_of=date(2026, 6, 30))
    paths = write_all(ds, tmp_path)
    invs, _, _ = read_file(paths["invoices"], kind="invoices")
    _, txns, _ = read_file(paths["payments"], kind="payments")
    assert invs == ds.invoices and txns == ds.txns


def test_detect_from_rows_directly():
    assert detect([["Date", "Transaction Type", "Num", "Customer", "Due Date", "Amount", "Open Balance"]]).kind \
        == "qb_aging_detail"
    assert detect([["Date", "Num", "Customer", "Due Date", "Amount", "Open Balance"]]).kind == "qb_invoice_list"
    assert detect([["Date", "Customer", "Amount", "Reference"]]).kind == "payments"
