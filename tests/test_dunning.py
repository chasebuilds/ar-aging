import re
import tomllib
from datetime import date
from pathlib import Path

import pytest
from conftest import inv

from ar_aging.core import Book
from ar_aging.dunning import DISCLAIMER, Stage, load_rules, parse_rules, plan, render

ROOT = Path(__file__).resolve().parents[1]


def test_example_rules_match_builtin():
    example = tomllib.loads((ROOT / "examples" / "dunning.example.toml").read_text(encoding="utf-8"))
    assert parse_rules(example) == load_rules()
    r = load_rules()
    assert [s.offset for s in r.stages] == [-5, 7, 21, 45, 60]


def _book():
    as_of = date(2026, 6, 30)
    return Book([inv("I-pre", "Alpha Co", "2026-06-01", "2026-07-03", 10000),   # due in 3 days -> before_due
                 inv("I-8", "Alpha Co", "2026-05-01", "2026-06-22", 20000),     # 8 days late -> overdue_7
                 inv("I-50", "Beta Co", "2026-04-01", "2026-05-11", 400000),    # 50 days -> overdue_45
                 inv("I-61", "Gamma Co", "2026-03-01", "2026-04-30", 5000),     # 61 days -> final
                 inv("I-d", "Gamma Co", "2026-03-01", "2026-04-30", 9000, disputed=True),
                 inv("I-tiny", "Delta Co", "2026-03-01", "2026-04-30", 500),
                 inv("I-new", "Delta Co", "2026-06-20", "2026-07-20", 7000)], [], as_of)


def test_stage_selection_hold_and_escalation():
    p = plan(_book(), load_rules())
    stages = {d.customer: d.stage.key for d in p.drafts}
    assert stages == {"Alpha Co": "overdue_7", "Beta Co": "overdue_45", "Gamma Co": "final"}
    held = {it.invoice_id: why for it, why in p.held}
    assert held == {"I-d": "disputed", "I-tiny": "below minimum balance"}
    esc = {d.customer: d.escalation for d in p.drafts}
    assert esc["Beta Co"].startswith("Owner phones")        # 4,000 >= 2,500 threshold
    assert esc["Gamma Co"] == ""                            # final stage but only 50.00 owed
    assert esc["Alpha Co"] == ""
    alpha = next(d for d in p.drafts if d.customer == "Alpha Co")
    assert {i.invoice_id for i in alpha.items} == {"I-pre", "I-8"}


def test_hold_list_from_rules(tmp_path):
    text = (ROOT / "examples" / "dunning.example.toml").read_text(encoding="utf-8")
    text = text.replace('customers = []', 'customers = ["Beta Co"]').replace('invoices = []', 'invoices = ["I-8"]')
    f = tmp_path / "rules.toml"
    f.write_text(text, encoding="utf-8")
    p = plan(_book(), load_rules(f))
    held = {it.invoice_id: why for it, why in p.held}
    assert held["I-50"] == "customer on hold list" and held["I-8"] == "invoice on hold list"
    assert "Beta Co" not in {d.customer for d in p.drafts}


@pytest.mark.parametrize("key", ["before_due", "overdue_7", "overdue_21", "overdue_45", "final"])
def test_every_template_renders_fully(key):
    rules = load_rules()
    stage = next(s for s in rules.stages if s.key == key)
    p = plan(_book(), rules)
    items = [i for i in p.items if i.customer == "Alpha Co"]
    subject, body = render(rules, stage, "Alpha Co", items, date(2026, 6, 30))
    placeholder = re.compile(r"\$\{?[A-Za-z_]")
    assert subject and not placeholder.search(subject)
    assert not placeholder.search(body)
    assert "I-pre" in body and "I-8" in body and "Example Supply Co." in body
    assert "invoices" in body or "invoice" in body


def test_singular_wording():
    rules = load_rules()
    p = plan(_book(), rules)
    items = [i for i in p.items if i.invoice_id == "I-pre"]
    stage = next(s for s in rules.stages if s.key == "final")
    _, body = render(rules, stage, "Alpha Co", items, date(2026, 6, 30))
    assert "following invoice remains unpaid" in body
    subject, body = render(rules, next(s for s in rules.stages if s.key == "before_due"), "Alpha Co", items,
                           date(2026, 6, 30))
    assert subject.startswith("Friendly reminder: 1 invoice due") and "invoice from Example Supply Co. is due" in body


def test_custom_template_dir_and_missing_variable(tmp_path):
    (tmp_path / "tpl").mkdir()
    (tmp_path / "tpl" / "before_due.txt").write_text("Subject: Hi $customer\nOwed $total by $nonexistent\n",
                                                     encoding="utf-8")
    text = (ROOT / "examples" / "dunning.example.toml").read_text(encoding="utf-8") + '\n[templates]\ndir = "tpl"\n'
    (tmp_path / "r.toml").write_text(text, encoding="utf-8")
    rules = load_rules(tmp_path / "r.toml")
    stage = Stage("before_due", "x", -5, "before_due")
    items = [i for i in plan(_book(), rules).items if i.invoice_id == "I-pre"]
    with pytest.raises(KeyError):
        render(rules, stage, "Alpha Co", items, date(2026, 6, 30))


def test_drafts_are_marked_and_disclaimer_is_written(tmp_path):
    from ar_aging.dunning import write

    p = plan(_book(), load_rules())
    paths = write(p, tmp_path)
    files = sorted(paths["drafts"].iterdir())
    assert len(files) == 3
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert text.startswith("DRAFT - NOT SENT")
        assert "\nTo: " in text and "\nSubject: " in text
    notice = paths["notice"].read_text(encoding="utf-8")
    assert "Not legal advice" in notice and "FDCPA" in notice and "third-party" in notice
    assert "FDCPA" in DISCLAIMER


def test_calendar_window():
    p = plan(_book(), load_rules())
    days = [e.day for e in p.events]
    assert min(days) == date(2026, 6, 30) and max(days) <= date(2026, 8, 14)
    assert any(e.uid == "I-new-before_due@ar-aging" and e.day == date(2026, 7, 15) for e in p.events)
