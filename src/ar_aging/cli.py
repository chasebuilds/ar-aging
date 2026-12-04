"""Command line: ar-aging {generate,age,metrics,score,dunning,report,eval}."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from . import __version__
from .aging import Buckets, age
from .core import Book, Invoice, Txn, fmt_money_human
from .dunning import DISCLAIMER, load_rules, plan, write
from .export import dumps, write_aging, write_scores
from .metrics import cei, days_to_pay, dso_countback, dso_standard, monthly_trend
from .readers import read_file
from .report import ReportInputs, build
from .score import score_open, train_on_book


def _date(s: str) -> date:
    return date.fromisoformat(s)


def add_inputs(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("input")
    g.add_argument("--data", type=Path, help="folder with invoices.csv and payments.csv (from `generate`)")
    g.add_argument("--invoices", type=Path, help="invoice CSV (generic layout, may also hold payment rows)")
    g.add_argument("--payments", type=Path, help="payments and credit memos CSV")
    g.add_argument("--qb", type=Path, help='CSV shaped like a QuickBooks "A/R Aging Detail" or "Invoice List"')
    g.add_argument("--inv-map", help="column override for the invoice file, e.g. id=Invoice #,amount=Total")
    g.add_argument("--pay-map", help="column override for the payments file, e.g. reference=Applied To")
    g.add_argument("--date-format", help="strptime format if detection guesses wrong, e.g. %%d/%%m/%%Y")
    g.add_argument("--as-of", type=_date, help="aging date, YYYY-MM-DD (default: latest date in the data)")
    g.add_argument("--basis", choices=["due", "invoice"], default="due", help="age by due date or invoice date")
    g.add_argument("--buckets", default="30,60,90", help="bucket upper edges in days (default 30,60,90)")


def load(args) -> Book:
    invoices: list[Invoice] = []
    txns: list[Txn] = []
    inv_path, pay_path = args.invoices, args.payments
    if args.data:
        inv_path = inv_path or args.data / "invoices.csv"
        pay_path = pay_path or (args.data / "payments.csv" if (args.data / "payments.csv").exists() else None)
    if not (inv_path or args.qb):
        raise SystemExit("give --data DIR, --invoices FILE or --qb FILE (try `ar-aging generate` for demo data)")
    if inv_path:
        i, t, _ = read_file(inv_path, args.inv_map, args.date_format, kind="invoices")
        invoices += i
        txns += t
    if pay_path:
        i, t, _ = read_file(pay_path, args.pay_map, args.date_format, kind="payments")
        txns += t
    if args.qb:
        i, t, lay = read_file(args.qb, args.inv_map, args.date_format)
        print(f"read {args.qb.name} as {lay.kind} (shaped-like reader, approximate)", file=sys.stderr)
        invoices += i
        txns += t
    book = Book(invoices, txns, args.as_of)
    for w in book.warnings[:10]:
        print(f"warning: {w}", file=sys.stderr)
    return book


def _table(rows: list[list[str]], right: set[int] | None = None) -> str:
    right = right or set()
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    out = []
    for k, r in enumerate(rows):
        out.append("  ".join(str(c).rjust(w) if i in right else str(c).ljust(w)
                             for i, (c, w) in enumerate(zip(r, widths, strict=True))))
        if k == 0:
            out.append("  ".join("-" * w for w in widths))
    return "\n".join(out)


def cmd_generate(args) -> int:
    from .synth import generate, write_all

    ds = generate(seed=args.seed, as_of=args.as_of or date(2026, 11, 30), months=args.months)
    paths = write_all(ds, args.out)
    print(f"{len(ds.invoices)} invoices, {len(ds.txns)} payments and credit memos for "
          f"{len(ds.profiles)} fictional customers, as of {ds.as_of}")
    for k, p in paths.items():
        print(f"  {k:<16} {p}")
    return 0


def cmd_age(args) -> int:
    book = load(args)
    r = age(book, book.as_of, args.basis, Buckets.parse(args.buckets))
    cols = [*r.labels, "unapplied", "total"]
    rows = [["customer", *cols]]
    for c, row in r.by_customer.items():
        rows.append([c, *(fmt_money_human(row[k]) for k in cols)])
    rows.append(["TOTAL", *(fmt_money_human(r.totals[k]) for k in cols)])
    print(f"A/R aging as of {r.as_of} by {r.basis} date\n")
    print(_table(rows, set(range(1, len(cols) + 1))))
    rec = r.reconcile
    print(f"\nreconcile: invoices {fmt_money_human(rec['invoiced'])} - payments {fmt_money_human(rec['payments'])}"
          f" - credits {fmt_money_human(rec['credits'])} = {fmt_money_human(rec['expected_open'])}; "
          f"aging total {fmt_money_human(rec['aging_total'])} -> {'OK' if rec['ok'] else 'MISMATCH'}")
    if args.out:
        for k, p in write_aging(r, args.out, xlsx=not args.no_xlsx).items():
            print(f"  wrote {k}: {p}")
    return 0 if rec["ok"] else 2


def cmd_metrics(args) -> int:
    book = load(args)
    a = book.as_of
    std = dso_standard(book, a, args.period)
    cb = dso_countback(book, a)
    c = cei(book, a - timedelta(days=args.period - 1), a)
    print(f"As of {a}")
    print(f"  DSO (standard, {args.period}-day): {std['dso']:.1f} days = A/R {fmt_money_human(std['ar'])} / "
          f"credit sales {fmt_money_human(std['sales'])} x {args.period}" if std["dso"] is not None else
          "  DSO: no sales in period")
    print(f"  DSO (countback): {cb['dso']:.1f} days, walking back "
          + ", ".join(f"{s['month']} ({s['fraction']:.0%} of {s['days']}d)" for s in cb["steps"]))
    if c["cei"] is not None:
        print(f"  CEI (last {args.period} days): {c['cei']:.1f}%")
    print("\nDays to pay (fully paid invoices)")
    rows = [["customer", "paid", "open", "avg days to pay", "avg days late", "paid late"]]
    d = days_to_pay(book)
    for cust, v in d.items():
        rows.append([cust, v["paid"], v["open"],
                     "-" if v["avg_days_to_pay"] is None else f"{v['avg_days_to_pay']:.1f}",
                     "-" if v["avg_days_late"] is None else f"{v['avg_days_late']:+.1f}",
                     "-" if v["share_late"] is None else f"{v['share_late']:.0%}"])
    print(_table(rows, {1, 2, 3, 4, 5}))
    trend = monthly_trend(book, a, args.months, args.period)
    print("\nTrend by month end")
    rows = [["month", "A/R", "past due", "DSO", "countback", "CEI %"]]
    for t in trend:
        rows.append([t["month"], fmt_money_human(t["ar"]), f"{t['past_due_share']:.0%}",
                     "-" if t["dso"] is None else f"{t['dso']:.1f}", f"{t['dso_countback']:.1f}",
                     "-" if t["cei"] is None else f"{t['cei']:.1f}"])
    print(_table(rows, {1, 2, 3, 4, 5}))
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        p = args.out / "metrics.json"
        p.write_text(dumps({"as_of": a, "dso_standard": std, "dso_countback": cb, "cei": c, "days_to_pay": d,
                            "trend": trend}), encoding="utf-8")
        print(f"\nwrote {p}")
    return 0


def _scores(book: Book):
    model, hist = train_on_book(book)
    return model, score_open(book, model, hist)


def cmd_score(args) -> int:
    book = load(args)
    model, rows = _scores(book)
    meta = model.meta
    print(f"trained on {meta['n_fit']} snapshots, calibrated on {meta['n_calibrate']} later ones "
          f"(history to {book.as_of})\n")
    for r in rows[: args.top]:
        flag = " [disputed]" if r["disputed"] else ""
        print(f"{r['rank']:>3}. {r['customer']}{flag}  {r['invoice_id']}  open {fmt_money_human(r['open'])}  "
              f"{r['days_past_due']:+d}d  P(paid 30d) {r['p_paid_30d']:.0%}")
        for x in r["reasons"]:
            print(f"       {x['direction']:<6} {x['contribution']:+.2f}  {x['label']}: {x['text']}")
    if args.out:
        for k, p in write_scores(rows, args.out).items():
            print(f"  wrote {k}: {p}")
    if args.model:
        args.model.parent.mkdir(parents=True, exist_ok=True)
        args.model.write_text(json.dumps(model.to_dict(), indent=2), encoding="utf-8")
        print(f"  wrote model: {args.model}")
    return 0


def cmd_dunning(args) -> int:
    book = load(args)
    rules = load_rules(args.rules)
    scores = {}
    if not args.no_score:
        try:
            scores = {r["invoice_id"]: r["p_paid_30d"] for r in _scores(book)[1]}
        except ValueError as e:
            print(f"(scores skipped: {e})", file=sys.stderr)
    p = plan(book, rules, book.as_of, scores)
    paths = write(p, args.out)
    print(f"{len(p.drafts)} draft letters, {len(p.held)} on the hold list, {len(p.events)} calendar follow-ups")
    for d in p.drafts:
        esc = f"  ESCALATE: {d.escalation}" if d.escalation else ""
        print(f"  {d.stage.name:<30} {d.customer:<26} {fmt_money_human(d.total):>12}{esc}")
    for k, v in paths.items():
        print(f"  wrote {k}: {v}")
    print(f"\nDrafts only, nothing was sent. {DISCLAIMER}")
    return 0


def cmd_report(args) -> int:
    book = load(args)
    r = age(book, book.as_of, args.basis, Buckets.parse(args.buckets))
    rules = load_rules(args.rules)
    model, scores = _scores(book)
    p = plan(book, rules, book.as_of, {s["invoice_id"]: s["p_paid_30d"] for s in scores})
    html = build(ReportInputs(book, r, monthly_trend(book, book.as_of, 12), days_to_pay(book), scores, p,
                              model.meta, company=rules.company, source=args.source))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html, encoding="utf-8")
    print(f"wrote {args.out} ({len(html) // 1024} KB)")
    return 0


def cmd_eval(args) -> int:
    from .evaluate import write as write_eval

    r = write_eval(args.out, seed=args.seed)
    print(f"train {r['n_train']} / test {r['n_test']} snapshots, cutoff {r['cutoff']}")
    for name, v in r["results"].items():
        print(f"  {name:<58} AUC {v['auc']:.3f}  Brier {v['brier']:.3f}  ECE {v['ece']:.3f}")
    if not r["sklearn_ran"]:
        print("  scikit-learn not installed: comparison not run")
    print(f"wrote {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ar-aging", description="A/R aging, collection metrics, payment-propensity "
                                 "scores and dunning drafts for small businesses. Drafts only; never sends.")
    ap.add_argument("--version", action="version", version=f"ar-aging {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("generate", help="write synthetic invoices and payments for a fictional business")
    p.add_argument("--out", type=Path, default=Path("data"))
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--as-of", type=_date)
    p.add_argument("--months", type=int, default=24)
    p.set_defaults(fn=cmd_generate)

    p = sub.add_parser("age", help="aging by customer with the reconcile check")
    add_inputs(p)
    p.add_argument("--out", type=Path, help="write aging CSV, JSON and XLSX here")
    p.add_argument("--no-xlsx", action="store_true")
    p.set_defaults(fn=cmd_age)

    p = sub.add_parser("metrics", help="DSO (standard and countback), CEI, days to pay, monthly trend")
    add_inputs(p)
    p.add_argument("--period", type=int, default=90, help="days in the DSO / CEI period")
    p.add_argument("--months", type=int, default=12)
    p.add_argument("--out", type=Path)
    p.set_defaults(fn=cmd_metrics)

    p = sub.add_parser("score", help="P(paid within 30 days) for each open invoice, with reasons")
    add_inputs(p)
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--out", type=Path)
    p.add_argument("--model", type=Path, help="save the fitted model as JSON")
    p.set_defaults(fn=cmd_score)

    p = sub.add_parser("dunning", help="reminder drafts, hold list, escalations and an ICS of follow-ups")
    add_inputs(p)
    p.add_argument("--rules", type=Path, help="dunning rules TOML (default: built-in rules)")
    p.add_argument("--out", type=Path, default=Path("out/dunning"))
    p.add_argument("--no-score", action="store_true", help="skip propensity scores in the calendar")
    p.set_defaults(fn=cmd_dunning)

    p = sub.add_parser("report", help="self-contained HTML report")
    add_inputs(p)
    p.add_argument("--rules", type=Path)
    p.add_argument("--out", type=Path, default=Path("out/report.html"))
    p.add_argument("--source", default="your data", help="label for the data source chip")
    p.set_defaults(fn=cmd_report)

    p = sub.add_parser("eval", help="time-split evaluation of the propensity score on synthetic history")
    p.add_argument("--out", type=Path, default=Path("eval/results.md"))
    p.add_argument("--seed", type=int, default=7)
    p.set_defaults(fn=cmd_eval)

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
