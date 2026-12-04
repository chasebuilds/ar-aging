from datetime import date

from ar_aging.core import Book
from ar_aging.dunning import load_rules, plan
from ar_aging.ics import calendar
from ar_aging.metrics import days_to_pay, monthly_trend
from ar_aging.report import ReportInputs, build
from ar_aging.score import score_open, train_on_book
from ar_aging.synth import generate, write_all


def _bytes(folder):
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def test_generator_is_deterministic(tmp_path):
    write_all(generate(seed=11), tmp_path / "a")
    write_all(generate(seed=11), tmp_path / "b")
    assert _bytes(tmp_path / "a") == _bytes(tmp_path / "b")
    write_all(generate(seed=12), tmp_path / "c")
    assert _bytes(tmp_path / "a")["invoices.csv"] != _bytes(tmp_path / "c")["invoices.csv"]


def _pipeline(seed):
    ds = generate(seed=seed, months=12, as_of=date(2026, 6, 30))
    b = Book(ds.invoices, ds.txns, ds.as_of)
    from ar_aging.aging import age

    model, hist = train_on_book(b)
    scores = score_open(b, model, hist)
    p = plan(b, load_rules(), b.as_of, {s["invoice_id"]: s["p_paid_30d"] for s in scores})
    html = build(ReportInputs(b, age(b), monthly_trend(b, b.as_of, 6), days_to_pay(b), scores, p, model.meta))
    return model.weights, [s["p_paid_30d"] for s in scores], calendar(p.events, b.as_of), html


def test_model_scores_ics_and_report_are_deterministic():
    assert _pipeline(5) == _pipeline(5)


def test_generated_names_are_fictional_and_emails_example_dot_com():
    ds = generate(seed=1)
    assert len(ds.profiles) >= 10
    assert set(ds.profiles.values()) >= {"prompt", "slow", "seasonal", "deteriorating", "disputes", "partial"}
    assert all(i.email.endswith("@example.com") for i in ds.invoices)
