"""Invoices, payments, credit memos and the payment-application engine.

Money is held as integer cents everywhere so the reconcile check is exact.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

PAYMENT = "payment"
CREDIT = "credit"


@dataclass(frozen=True)
class Invoice:
    id: str
    customer: str
    date: date
    due: date
    amount: int  # cents, > 0
    disputed: bool = False
    email: str = ""


@dataclass(frozen=True)
class Txn:
    """A customer payment or a credit memo. `refs` names invoices it should go to first."""

    id: str
    customer: str
    date: date
    amount: int  # cents, > 0
    kind: str = PAYMENT
    refs: tuple[str, ...] = ()
    auto_apply: bool = True  # False keeps any unreferenced money unapplied (as a source report showed it)


@dataclass(frozen=True)
class Application:
    txn_id: str
    invoice_id: str
    customer: str
    date: date
    amount: int
    kind: str


def to_cents(value: str | int | float | Decimal) -> int:
    """Parse '1,234.56', '$12', '(5.00)', '-3' into cents. Parentheses mean negative."""
    if isinstance(value, int):
        return value * 100
    s = str(value).strip().replace("$", "").replace(",", "").replace(" ", "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if s.endswith("-"):
        neg, s = True, s[:-1]
    if not s:
        raise ValueError("empty amount")
    try:
        d = Decimal(s)
    except InvalidOperation as e:
        raise ValueError(f"not an amount: {value!r}") from e
    cents = int((d * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return -cents if neg else cents


def fmt_money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    c = abs(cents)
    return f"{sign}{c // 100}.{c % 100:02d}"


def fmt_money_human(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    c = abs(cents)
    return f"{sign}${c // 100:,}.{c % 100:02d}"


class Book:
    """Applies every payment and credit memo dated on or before `as_of`.

    Rules, in date order (invoices before money on the same day):
      1. A transaction first pays the invoices it references, if they belong to the same customer and are open.
      2. What is left pays that customer's open invoices oldest first (due date, then invoice date, then id).
         Disputed invoices are skipped here: a customer withholding on a dispute pays it only by reference.
      3. Anything still left is an unapplied credit on the customer's account (an overpayment or an
         unallocated credit memo). It is shown as its own negative column in the aging, never dropped.
    """

    def __init__(self, invoices: list[Invoice], txns: list[Txn], as_of: date | None = None):
        ids = [i.id for i in invoices]
        if len(ids) != len(set(ids)):
            dup = sorted({x for x in ids if ids.count(x) > 1})
            raise ValueError(f"duplicate invoice ids: {dup[:5]}")
        for t in txns:
            if t.kind not in (PAYMENT, CREDIT):
                raise ValueError(f"unknown transaction kind {t.kind!r} on {t.id}")
            if t.amount <= 0:
                raise ValueError(f"transaction {t.id} must have a positive amount")
        for i in invoices:
            if i.amount <= 0:
                raise ValueError(f"invoice {i.id} must have a positive amount")
        if as_of is None:
            dates = [i.date for i in invoices] + [t.date for t in txns]
            as_of = max(dates) if dates else date.today()
        self.as_of = as_of
        self.invoices = sorted((i for i in invoices if i.date <= as_of), key=lambda i: (i.date, i.id))
        self.txns = sorted((t for t in txns if t.date <= as_of), key=lambda t: (t.date, t.id))
        self.by_id = {i.id: i for i in self.invoices}
        self.applications: list[Application] = []
        self.unapplied: dict[str, int] = {}
        self.warnings: list[str] = []
        self._run()
        self._index()

    def _run(self) -> None:
        events = [(i.date, 0, i.id, i) for i in self.invoices] + [(t.date, 1, t.id, t) for t in self.txns]
        events.sort(key=lambda e: (e[0], e[1], e[2]))
        balance: dict[str, int] = {}
        open_by_cust: dict[str, list[Invoice]] = defaultdict(list)
        for _, kind, _, obj in events:
            if kind == 0:
                balance[obj.id] = obj.amount
                open_by_cust[obj.customer].append(obj)
                continue
            t: Txn = obj
            left = t.amount

            def apply(inv: Invoice, amt: int, t: Txn = t) -> None:
                balance[inv.id] -= amt
                self.applications.append(Application(t.id, inv.id, t.customer, t.date, amt, t.kind))

            for ref in t.refs:
                inv = self.by_id.get(ref)
                if inv is None or inv.date > t.date:
                    self.warnings.append(f"{t.id}: reference {ref!r} is not an invoice issued by {t.date}")
                    continue
                if inv.customer != t.customer:
                    self.warnings.append(f"{t.id}: reference {ref!r} belongs to {inv.customer!r}, ignored")
                    continue
                amt = min(left, balance[ref])
                if amt > 0:
                    apply(inv, amt)
                    left -= amt
            if left > 0 and t.auto_apply:
                queue = sorted(
                    (i for i in open_by_cust[t.customer] if balance[i.id] > 0 and not i.disputed),
                    key=lambda i: (i.due, i.date, i.id),
                )
                for inv in queue:
                    if left == 0:
                        break
                    amt = min(left, balance[inv.id])
                    apply(inv, amt)
                    left -= amt
            if left > 0:
                self.unapplied[t.id] = left
            open_by_cust[t.customer] = [i for i in open_by_cust[t.customer] if balance[i.id] > 0]

    def _index(self) -> None:
        self.apps_by_invoice: dict[str, list[Application]] = defaultdict(list)
        for a in self.applications:
            self.apps_by_invoice[a.invoice_id].append(a)
        self._cum: dict[str, tuple[list[date], list[int]]] = {}
        for inv_id, apps in self.apps_by_invoice.items():
            dates, cum, run = [], [], 0
            for a in apps:  # already in date order
                run += a.amount
                if dates and dates[-1] == a.date:
                    cum[-1] = run
                else:
                    dates.append(a.date)
                    cum.append(run)
            self._cum[inv_id] = (dates, cum)
        self.txn_by_id = {t.id: t for t in self.txns}

    # ---- queries -------------------------------------------------------------------------------
    def applied_by(self, inv_id: str, d: date) -> int:
        dates, cum = self._cum.get(inv_id, ([], []))
        k = bisect_right(dates, d)
        return cum[k - 1] if k else 0

    def balance(self, inv_id: str, d: date | None = None) -> int:
        d = d or self.as_of
        inv = self.by_id[inv_id]
        if inv.date > d:
            return 0
        return inv.amount - self.applied_by(inv_id, d)

    def paid_date(self, inv_id: str) -> date | None:
        """Date the balance first reached zero, or None if still open at as_of."""
        dates, cum = self._cum.get(inv_id, ([], []))
        amount = self.by_id[inv_id].amount
        for d, c in zip(dates, cum, strict=True):
            if c >= amount:
                return d
        return None

    def open_invoices(self, d: date | None = None) -> list[tuple[Invoice, int]]:
        d = d or self.as_of
        out = []
        for inv in self.invoices:
            if inv.date > d:
                break
            b = self.balance(inv.id, d)
            if b > 0:
                out.append((inv, b))
        return out

    def unapplied_by_customer(self, d: date | None = None) -> dict[str, int]:
        d = d or self.as_of
        out: dict[str, int] = defaultdict(int)
        for tid, left in self.unapplied.items():
            t = self.txn_by_id[tid]
            if t.date <= d:
                out[t.customer] += left
        return dict(out)

    def totals(self, d: date | None = None) -> dict[str, int]:
        d = d or self.as_of
        inv = sum(i.amount for i in self.invoices if i.date <= d)
        pay = sum(t.amount for t in self.txns if t.date <= d and t.kind == PAYMENT)
        cred = sum(t.amount for t in self.txns if t.date <= d and t.kind == CREDIT)
        return {"invoiced": inv, "payments": pay, "credits": cred, "net": inv - pay - cred}

    def ar_total(self, d: date) -> int:
        """Gross receivables: open invoice balances (unapplied credits not netted)."""
        return sum(b for _, b in self.open_invoices(d))

    def ar_current(self, d: date) -> int:
        return sum(b for inv, b in self.open_invoices(d) if inv.due >= d)

    def sales(self, start: date, end: date) -> int:
        """Invoiced amount dated in [start, end]."""
        return sum(i.amount for i in self.invoices if start <= i.date <= end)

    def customers(self) -> list[str]:
        return sorted({i.customer for i in self.invoices} | {t.customer for t in self.txns})


def day_before(d: date) -> date:
    return d - timedelta(days=1)
