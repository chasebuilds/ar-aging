from datetime import date, timedelta

import pytest

from ar_aging.core import Book
from ar_aging.score import FEATURES, History, check_explanation, fit, score_open, snapshots, train_on_book


def test_explanations_add_up_to_the_score(demo):
    _, b = demo
    model, hist = train_on_book(b)
    for inv, _ in b.open_invoices():
        x = hist.features(inv, b.as_of)
        assert check_explanation(model, x) < 1e-9
        assert len(model.explain(x, top=0)) == len(FEATURES)


def test_features_use_only_the_past(demo):
    """Features at t must not change when events after t are removed."""
    ds, full = demo
    t = date(2026, 3, 15)
    cut = Book(ds.invoices, ds.txns, t)
    h_full, h_cut = History(full), History(cut)
    for inv, _ in cut.open_invoices(t):
        assert h_full.features(inv, t) == pytest.approx(h_cut.features(inv, t))
        assert h_full.last_late(inv.customer, t) == h_cut.last_late(inv.customer, t)


def test_snapshot_labels_and_windows(demo):
    _, b = demo
    hist = History(b)
    cutoff = date(2026, 5, 31)
    rows = snapshots(b, hist, label_by=cutoff)
    assert rows and all(r.t + timedelta(days=30) <= cutoff for r in rows)
    for r in rows[:200]:
        pd = hist.paid_date[r.invoice_id]
        assert r.y == int(pd is not None and pd <= r.t + timedelta(days=30))
        assert b.balance(r.invoice_id, r.t) > 0


def test_scores_are_probabilities_and_ranked(demo):
    _, b = demo
    model, hist = train_on_book(b)
    rows = score_open(b, model, hist)
    assert len(rows) == len(b.open_invoices())
    assert all(0 < r["p_paid_30d"] < 1 for r in rows)
    risk = [r["at_risk"] for r in rows]
    assert risk == sorted(risk, reverse=True)
    assert all(len(r["reasons"]) == 3 and r["reasons"][0]["text"] for r in rows)


def test_model_roundtrip(demo):
    from ar_aging.score import Model

    _, b = demo
    model, hist = train_on_book(b)
    clone = Model.from_dict(model.to_dict())
    inv = b.open_invoices()[0][0]
    x = hist.features(inv, b.as_of)
    assert clone.proba(x) == model.proba(x)


def test_fit_needs_data():
    with pytest.raises(ValueError):
        fit([])
