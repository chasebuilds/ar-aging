"""Write aging, metrics and scores to CSV, JSON and (if openpyxl is installed) XLSX."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

from .aging import AgingReport
from .core import fmt_money


def _jsonable(o):
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [_jsonable(v) for v in o]
    if isinstance(o, float):
        return round(o, 6)
    return o


def dumps(o) -> str:
    return json.dumps(_jsonable(o), indent=2, sort_keys=False) + "\n"


def aging_dict(r: AgingReport) -> dict:
    money = lambda d: {k: fmt_money(v) for k, v in d.items()}  # noqa: E731
    return {
        "as_of": r.as_of, "basis": r.basis, "buckets": r.labels,
        "customers": {c: money(row) for c, row in r.by_customer.items()},
        "totals": money(r.totals),
        "reconcile": {k: (fmt_money(v) if isinstance(v, int) and not isinstance(v, bool) else v)
                      for k, v in r.reconcile.items()},
        "lines": [{"invoice_id": ln.invoice_id, "customer": ln.customer, "invoice_date": ln.invoice_date,
                   "due_date": ln.due_date, "days": ln.days, "bucket": ln.bucket, "amount": fmt_money(ln.amount),
                   "open": fmt_money(ln.open), "disputed": ln.disputed} for ln in r.lines],
    }


def write_aging(r: AgingReport, out: Path, xlsx: bool = True) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    cols = [*r.labels, "unapplied", "total"]
    p = out / "aging_summary.csv"
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["customer", *cols])
        for c, row in r.by_customer.items():
            w.writerow([c, *(fmt_money(row[k]) for k in cols)])
        w.writerow(["TOTAL", *(fmt_money(r.totals[k]) for k in cols)])
    paths["summary_csv"] = p
    p = out / "aging_detail.csv"
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["invoice_id", "customer", "invoice_date", "due_date", "days", "bucket", "amount", "open",
                    "disputed"])
        for ln in r.lines:
            w.writerow([ln.invoice_id, ln.customer, ln.invoice_date.isoformat(), ln.due_date.isoformat(), ln.days,
                        ln.bucket, fmt_money(ln.amount), fmt_money(ln.open), "yes" if ln.disputed else ""])
    paths["detail_csv"] = p
    p = out / "aging.json"
    p.write_text(dumps(aging_dict(r)), encoding="utf-8")
    paths["json"] = p
    if xlsx:
        x = write_xlsx(r, out / "aging.xlsx")
        if x:
            paths["xlsx"] = x
    return paths


def write_xlsx(r: AgingReport, path: Path) -> Path | None:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError:
        return None
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    cols = [*r.labels, "unapplied", "total"]
    ws.append([f"A/R aging as of {r.as_of.isoformat()} (by {r.basis} date)"])
    ws.append(["customer", *cols])
    for c, row in r.by_customer.items():
        ws.append([c, *(row[k] / 100 for k in cols)])
    ws.append(["TOTAL", *(r.totals[k] / 100 for k in cols)])
    ws.append([])
    ws.append(["Reconcile", "ok" if r.reconcile["ok"] else "MISMATCH",
               f"difference {fmt_money(r.reconcile['difference'])}"])
    for cell in ws[2]:
        cell.font = Font(bold=True)
    for row in ws.iter_rows(min_row=3, min_col=2):
        for cell in row:
            if isinstance(cell.value, float):
                cell.number_format = "#,##0.00"
    ws.column_dimensions["A"].width = 28
    d = wb.create_sheet("Detail")
    d.append(["invoice_id", "customer", "invoice_date", "due_date", "days", "bucket", "amount", "open", "disputed"])
    for ln in r.lines:
        d.append([ln.invoice_id, ln.customer, ln.invoice_date, ln.due_date, ln.days, ln.bucket, ln.amount / 100,
                  ln.open / 100, "yes" if ln.disputed else ""])
    wb.save(path)
    return path


def write_scores(rows: list[dict], out: Path) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    p = out / "scores.csv"
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["rank", "invoice_id", "customer", "due_date", "days_past_due", "open", "p_paid_30d", "at_risk",
                    "reason_1", "reason_2", "reason_3"])
        for r in rows:
            reasons = [f"{x['direction']}: {x['text']} ({x['contribution']:+.2f})" for x in r["reasons"]]
            w.writerow([r["rank"], r["invoice_id"], r["customer"], r["due_date"].isoformat(), r["days_past_due"],
                        fmt_money(r["open"]), f"{r['p_paid_30d']:.4f}", fmt_money(round(r["at_risk"])),
                        *(reasons + ["", "", ""])[:3]])
    j = out / "scores.json"
    j.write_text(dumps([{**r, "open": fmt_money(r["open"]), "amount": fmt_money(r["amount"]),
                         "at_risk": fmt_money(round(r["at_risk"]))} for r in rows]), encoding="utf-8")
    return {"csv": p, "json": j}
