"""Dunning plan: which reminder stage each open invoice has reached, drafts per customer, a hold list,
escalations and a calendar of follow-ups. It writes drafts only and never sends anything.
"""

from __future__ import annotations

import csv
import tomllib
from dataclasses import dataclass, field
from datetime import date, timedelta
from importlib import resources
from pathlib import Path
from string import Template

from .core import Book, fmt_money, fmt_money_human, to_cents
from .ics import Event, calendar
from .synth import slug

DISCLAIMER = (
    "Not legal advice. These are draft reminders for you to review, edit and send yourself; this tool never "
    "sends anything. Rules on collecting debts vary by country, state and type of debt. As general "
    "information only: in the United States the Fair Debt Collection Practices Act (FDCPA) applies mainly "
    "to third-party debt collectors rather than to a business collecting its own invoices, but some state "
    "laws reach further. Check with a qualified professional before escalating a collection."
)


@dataclass(frozen=True)
class Stage:
    key: str
    name: str
    offset: int
    template: str
    escalate: bool = False


@dataclass
class Rules:
    company: str
    sender_name: str
    sender_email: str
    sender_phone: str
    payment_instructions: str
    stages: list[Stage]
    horizon_days: int = 45
    escalate_min: int = 0
    escalate_action: str = ""
    final_action: str = ""
    hold_customers: set[str] = field(default_factory=set)
    hold_invoices: set[str] = field(default_factory=set)
    hold_disputed: bool = True
    hold_min: int = 0
    template_dir: Path | None = None


def parse_rules(data: dict, base: Path | None = None) -> Rules:
    s = data.get("sender", {})
    stages = [Stage(st["key"], st.get("name", st["key"]), int(st["offset_days"]), st.get("template", st["key"]),
                    bool(st.get("escalate", False))) for st in data.get("stage", [])]
    if not stages:
        raise ValueError("dunning rules need at least one [[stage]]")
    stages.sort(key=lambda st: st.offset)
    if len({st.key for st in stages}) != len(stages):
        raise ValueError("stage keys must be unique")
    esc, hold = data.get("escalation", {}), data.get("hold", {})
    tdir = data.get("templates", {}).get("dir")
    return Rules(
        company=s.get("company", "Your Company"), sender_name=s.get("name", "Accounts Receivable"),
        sender_email=s.get("email", "ar@example.com"), sender_phone=s.get("phone", ""),
        payment_instructions=s.get("payment_instructions", ""), stages=stages,
        horizon_days=int(data.get("schedule", {}).get("horizon_days", 45)),
        escalate_min=to_cents(str(esc.get("min_balance", 0))), escalate_action=esc.get("action", ""),
        final_action=esc.get("final_action", ""), hold_customers=set(hold.get("customers", [])),
        hold_invoices=set(hold.get("invoices", [])), hold_disputed=bool(hold.get("disputed", True)),
        hold_min=to_cents(str(hold.get("min_balance", 0))),
        template_dir=(base / tdir) if (tdir and base) else (Path(tdir) if tdir else None),
    )


def load_rules(path: str | Path | None = None) -> Rules:
    if path is None:
        text = resources.files("ar_aging").joinpath("dunning_default.toml").read_text(encoding="utf-8")
        return parse_rules(tomllib.loads(text))
    p = Path(path)
    return parse_rules(tomllib.loads(p.read_text(encoding="utf-8")), p.parent)


def load_template(rules: Rules, name: str) -> Template:
    if rules.template_dir and (rules.template_dir / f"{name}.txt").exists():
        text = (rules.template_dir / f"{name}.txt").read_text(encoding="utf-8")
    else:
        text = resources.files("ar_aging").joinpath("templates", f"{name}.txt").read_text(encoding="utf-8")
    return Template(text)


@dataclass
class Item:
    invoice_id: str
    customer: str
    email: str
    invoice_date: date
    due: date
    days_past_due: int
    open: int
    stage: Stage | None
    p_paid_30d: float | None = None


@dataclass
class Draft:
    customer: str
    email: str
    stage: Stage
    items: list[Item]
    subject: str
    body: str
    escalation: str = ""

    @property
    def total(self) -> int:
        return sum(i.open for i in self.items)

    @property
    def filename(self) -> str:
        return f"{slug(self.customer)}_{self.stage.key}.txt"

    def text(self, as_of: date) -> str:
        head = [
            "DRAFT - NOT SENT. Review and edit before use. Delete this header block before sending.",
            f"Prepared: {as_of.isoformat()}  Stage: {self.stage.name}  Balance: {fmt_money_human(self.total)}",
        ]
        if self.escalation:
            head.append(f"Internal follow-up: {self.escalation}")
        head.append("-" * 72)
        return "\n".join(head) + f"\nTo: {self.email or '(no email on file)'}\nSubject: {self.subject}\n\n{self.body}"


@dataclass
class Plan:
    as_of: date
    rules: Rules
    items: list[Item]
    held: list[tuple[Item, str]]
    drafts: list[Draft]
    events: list[Event]

    def schedule_rows(self) -> list[dict]:
        return [{"date": e.day.isoformat(), "summary": e.summary, "uid": e.uid, "type": e.categories}
                for e in self.events]


def _stage_for(rules: Rules, dpd: int) -> Stage | None:
    reached = [s for s in rules.stages if s.offset <= dpd]
    return reached[-1] if reached else None


def _hold_reason(rules: Rules, inv, bal: int) -> str | None:
    if inv.customer in rules.hold_customers:
        return "customer on hold list"
    if inv.id in rules.hold_invoices:
        return "invoice on hold list"
    if rules.hold_disputed and inv.disputed:
        return "disputed"
    if bal < rules.hold_min:
        return "below minimum balance"
    return None


def render(rules: Rules, stage: Stage, customer: str, items: list[Item], as_of: date) -> tuple[str, str]:
    """Fill a string.Template. Returns (subject, body). The template's first line is 'Subject: ...'."""
    n = len(items)
    lines = []
    for it in sorted(items, key=lambda i: (i.due, i.invoice_id)):
        if it.days_past_due > 0:
            when = f"{it.days_past_due} days past due"
        elif it.days_past_due == 0:
            when = "due today"
        else:
            when = f"due in {-it.days_past_due} days"
        lines.append(f"  {it.invoice_id:<12} issued {it.invoice_date.isoformat()}  due {it.due.isoformat()}  "
                     f"{when:<18} {fmt_money_human(it.open):>12}")
    values = {
        "greeting": f"Hello {customer} accounts payable team,",
        "customer": customer, "company": rules.company, "sender_name": rules.sender_name,
        "sender_email": rules.sender_email, "sender_phone": rules.sender_phone,
        "payment_instructions": rules.payment_instructions,
        "invoice_lines": "\n".join(lines), "total": fmt_money_human(sum(i.open for i in items)),
        "count": str(n), "invoice_word": "invoice" if n == 1 else "invoices",
        "count_phrase": "1 invoice" if n == 1 else f"{n} invoices",
        "remains": "remains" if n == 1 else "remain", "will_be": "is" if n == 1 else "are",
        "oldest_due": min(i.due for i in items).isoformat(), "as_of": as_of.isoformat(),
        "reply_by": (as_of + timedelta(days=10)).isoformat(),
    }
    text = load_template(rules, stage.template).substitute(values)
    first, _, rest = text.partition("\n")
    if not first.lower().startswith("subject:"):
        raise ValueError(f"template {stage.template!r} must start with a 'Subject:' line")
    return first.split(":", 1)[1].strip(), rest.lstrip("\n")


def plan(book: Book, rules: Rules, as_of: date | None = None, scores: dict[str, float] | None = None) -> Plan:
    as_of = as_of or book.as_of
    scores = scores or {}
    items, held = [], []
    for inv, bal in book.open_invoices(as_of):
        dpd = (as_of - inv.due).days
        it = Item(inv.id, inv.customer, inv.email, inv.date, inv.due, dpd, bal, _stage_for(rules, dpd),
                  scores.get(inv.id))
        reason = _hold_reason(rules, inv, bal)
        if reason:
            held.append((it, reason))
        else:
            items.append(it)
    by_cust: dict[str, list[Item]] = {}
    for it in items:
        if it.stage is not None:
            by_cust.setdefault(it.customer, []).append(it)
    drafts = []
    events: list[Event] = []
    order = {s.key: i for i, s in enumerate(rules.stages)}
    final_key = rules.stages[-1].key
    for cust in sorted(by_cust):
        its = by_cust[cust]
        stage = max((i.stage for i in its), key=lambda s: order[s.key])
        subject, body = render(rules, stage, cust, its, as_of)
        total = sum(i.open for i in its)
        esc = ""
        if stage.escalate and total >= rules.escalate_min:
            esc = rules.final_action if stage.key == final_key and rules.final_action else rules.escalate_action
        email = next((i.email for i in its if i.email), "")
        drafts.append(Draft(cust, email, stage, its, subject, body, esc))
        events.append(Event(f"{as_of:%Y%m%d}-{slug(cust)}-{stage.key}@ar-aging", as_of,
                            f"Review and send: {stage.name} to {cust} ({fmt_money_human(total)})",
                            f"Draft file: {slug(cust)}_{stage.key}.txt" + (f"\nEscalation: {esc}" if esc else ""),
                            "review"))
    end = as_of + timedelta(days=rules.horizon_days)
    for it in sorted(items, key=lambda i: (i.due, i.invoice_id)):
        for st in rules.stages:
            day = it.due + timedelta(days=st.offset)
            if as_of < day <= end:
                p = f", P(paid 30d) {it.p_paid_30d:.0%}" if it.p_paid_30d is not None else ""
                events.append(Event(f"{it.invoice_id}-{st.key}@ar-aging", day,
                                    f"{st.name}: {it.customer} {it.invoice_id} ({fmt_money_human(it.open)}{p})",
                                    f"Invoice {it.invoice_id} due {it.due.isoformat()}. "
                                    f"If still unpaid, prepare the '{st.name}' draft.", st.key))
    events.sort(key=lambda e: (e.day, e.uid))
    return Plan(as_of, rules, items, held, drafts, events)


def write(p: Plan, out: Path) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    ddir = out / "drafts"
    ddir.mkdir(exist_ok=True)
    for d in p.drafts:
        (ddir / d.filename).write_text(d.text(p.as_of), encoding="utf-8", newline="\n")
    (out / "NOTICE.txt").write_text(DISCLAIMER + "\n", encoding="utf-8")
    with (out / "schedule.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["date", "type", "summary", "uid"])
        w.writeheader()
        for r in p.schedule_rows():
            w.writerow(r)
    with (out / "hold.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["invoice_id", "customer", "due_date", "days_past_due", "open", "reason"])
        for it, reason in p.held:
            w.writerow([it.invoice_id, it.customer, it.due.isoformat(), it.days_past_due, fmt_money(it.open), reason])
    ics = out / "followups.ics"
    ics.write_bytes(calendar(p.events, p.as_of).encode("utf-8"))
    return {"drafts": ddir, "schedule": out / "schedule.csv", "hold": out / "hold.csv", "ics": ics,
            "notice": out / "NOTICE.txt"}
