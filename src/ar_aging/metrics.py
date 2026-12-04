"""Collection metrics: DSO (standard and countback), CEI, days to pay, and a monthly trend.

All amounts are integer cents. Ratios are floats.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from statistics import mean

from .core import Book


def month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def add_months(d: date, n: int) -> tuple[int, int]:
    k = d.year * 12 + (d.month - 1) + n
    return k // 12, k % 12 + 1


def dso_standard(book: Book, as_of: date, period_days: int = 90) -> dict:
    """DSO = ending receivables / credit sales in the period * days in the period.

    The period is the `period_days` days ending on `as_of` (inclusive).
    """
    start = as_of - timedelta(days=period_days - 1)
    ar = book.ar_total(as_of)
    sales = book.sales(start, as_of)
    dso = ar / sales * period_days if sales else None
    return {"dso": dso, "ar": ar, "sales": sales, "period_days": period_days, "start": start, "end": as_of}


def dso_countback(book: Book, as_of: date, max_months: int = 24) -> dict:
    """Countback DSO: walk back month by month, using up receivables against each month's sales.

    Start from receivables at `as_of`. The current (possibly partial) month counts the days from the 1st
    to `as_of`. While the receivables left are at least that month's sales, subtract the sales and add all
    the month's days. In the first month where they are not, add only the matching fraction of its days.
    """
    ar = book.ar_total(as_of)
    left, days, steps = ar, 0.0, []
    y, m = as_of.year, as_of.month
    for i in range(max_months):
        first = date(y, m, 1)
        last = as_of if i == 0 else month_end(y, m)
        n_days = (last - first).days + 1
        s = book.sales(first, last)
        if left <= 0:
            break
        if s > 0 and left < s:
            days += n_days * left / s
            steps.append({"month": f"{y}-{m:02d}", "sales": s, "days": n_days, "used": left, "fraction": left / s})
            left = 0
            break
        days += n_days
        steps.append({"month": f"{y}-{m:02d}", "sales": s, "days": n_days, "used": s, "fraction": 1.0})
        left -= s
        y, m = add_months(first, -1)
    return {"dso": days if ar else 0.0, "ar": ar, "steps": steps, "exhausted": left > 0}


def cei(book: Book, start: date, end: date) -> dict:
    """Collection effectiveness index for [start, end].

    CEI = (begin AR + credit sales - ending total AR) / (begin AR + credit sales - ending current AR) * 100
    Begin AR is measured at the end of the day before `start`. "Current" means not yet past due at `end`.
    """
    begin = book.ar_total(start - timedelta(days=1))
    sales = book.sales(start, end)
    end_total = book.ar_total(end)
    end_current = book.ar_current(end)
    denom = begin + sales - end_current
    value = (begin + sales - end_total) / denom * 100 if denom else None
    return {"cei": value, "begin_ar": begin, "sales": sales, "end_ar": end_total, "end_current": end_current,
            "start": start, "end": end}


def days_to_pay(book: Book) -> dict[str, dict]:
    """Per customer: invoices fully paid by as_of, mean days to pay (from invoice date), mean days late
    (from due date, negative = early), amount-weighted days to pay, and share paid late."""
    out: dict[str, dict] = {}
    rows: dict[str, list] = {}
    open_count: dict[str, int] = {}
    for inv in book.invoices:
        pd = book.paid_date(inv.id)
        if pd is None:
            open_count[inv.customer] = open_count.get(inv.customer, 0) + 1
            continue
        rows.setdefault(inv.customer, []).append(((pd - inv.date).days, (pd - inv.due).days, inv.amount))
    for c in book.customers():
        r = rows.get(c, [])
        if r:
            w = sum(a for _, _, a in r)
            out[c] = {
                "paid": len(r),
                "open": open_count.get(c, 0),
                "avg_days_to_pay": mean(x for x, _, _ in r),
                "avg_days_late": mean(x for _, x, _ in r),
                "weighted_days_to_pay": sum(x * a for x, _, a in r) / w,
                "share_late": sum(1 for _, x, _ in r if x > 0) / len(r),
            }
        else:
            out[c] = {"paid": 0, "open": open_count.get(c, 0), "avg_days_to_pay": None, "avg_days_late": None,
                      "weighted_days_to_pay": None, "share_late": None}
    return out


def monthly_trend(book: Book, as_of: date, months: int = 12, period_days: int = 90) -> list[dict]:
    """One row per month end (the last row is `as_of` itself): AR, % past due, DSO both ways, CEI for the month."""
    out = []
    for k in range(months - 1, -1, -1):
        y, m = add_months(as_of, -k)
        end = as_of if k == 0 else month_end(y, m)
        start = date(y, m, 1)
        if book.invoices and end < book.invoices[0].date:
            continue
        ar = book.ar_total(end)
        cur = book.ar_current(end)
        out.append({
            "month": f"{y}-{m:02d}",
            "end": end,
            "ar": ar,
            "past_due_share": (ar - cur) / ar if ar else 0.0,
            "dso": dso_standard(book, end, period_days)["dso"],
            "dso_countback": dso_countback(book, end)["dso"],
            "cei": cei(book, start, end)["cei"],
            "sales": book.sales(start, end),
        })
    return out
