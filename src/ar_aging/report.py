"""Self-contained HTML report in the frosted-glass style: blurred translucent panels over a painted
warm room, a pill bar on top and a pill dock of views. All charts are inline SVG built here; the page
loads nothing from the network."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from html import escape
from importlib import resources

from .aging import AgingReport
from .core import Book, fmt_money_human
from .dunning import DISCLAIMER, Plan
from .metrics import cei, dso_countback, dso_standard

BUCKET_COLORS = ["var(--b0)", "var(--b1)", "var(--b2)", "var(--b3)", "var(--b4)"]


def _bc(i: int, n: int) -> str:
    if n <= len(BUCKET_COLORS):
        return BUCKET_COLORS[min(i, len(BUCKET_COLORS) - 1)] if i < n - 1 else BUCKET_COLORS[-1]
    return BUCKET_COLORS[min(i * len(BUCKET_COLORS) // n, len(BUCKET_COLORS) - 1)]


def m(c: int | float) -> str:
    return escape(fmt_money_human(int(round(c))))


def m0(c: int | float) -> str:
    """Whole dollars for tiles."""
    d = int(round(c / 100))
    return f"-${-d:,}" if d < 0 else f"${d:,}"


def info(key: str) -> str:
    return f'<span class="i" data-tip="{key}" tabindex="0" aria-label="What does this mean?">?</span>'


def legend(labels: list[str]) -> str:
    n = len(labels)
    return '<div class="legend">' + "".join(
        f'<span><i class="sw" style="--c:{_bc(i, n)}"></i>{escape(lab)}</span>' for i, lab in enumerate(labels)
    ) + "</div>"


def stacked_bars(r: AgingReport, limit: int | None = None) -> str:
    labels = r.labels
    rows = sorted(((c, row) for c, row in r.by_customer.items()),
                  key=lambda t: -sum(t[1][lab] for lab in labels))
    if limit:
        rows = rows[:limit]
    biggest = max((sum(row[lab] for lab in labels) for _, row in rows), default=0) or 1
    out = ['<div class="fc">']
    for c, row in rows:
        gross = sum(row[lab] for lab in labels)
        x = 0.0
        rects = []
        for i, lab in enumerate(labels):
            v = row[lab]
            if v <= 0:
                continue
            w = v / biggest * 1000
            rects.append(f'<rect x="{x:.2f}" y="0" width="{max(w, 1.5):.2f}" height="20" rx="3" '
                         f'style="fill:{_bc(i, len(labels))}"><title>{escape(c)}: {escape(lab)} {m(v)}</title></rect>')
            x += w
        past = gross - row[labels[0]]
        sub = f"{m(past)} past due" if past else "nothing past due"
        if row["unapplied"]:
            sub += f", {m(-row['unapplied'])} unapplied credit"
        aria = ", ".join(f"{lab} {fmt_money_human(row[lab])}" for lab in labels if row[lab])
        out.append(
            f'<div class="row"><div class="name">{escape(c)}<small>{sub}</small></div>'
            f'<svg class="sb" viewBox="0 0 1000 20" preserveAspectRatio="none" role="img" '
            f'aria-label="{escape(c)}: {escape(aria)}">{"".join(rects)}</svg>'
            f'<div class="val num">{m(row["total"])}</div></div>')
    out.append("</div>")
    return "".join(out)


def total_bar(r: AgingReport) -> str:
    labels = r.labels
    gross = sum(r.totals[lab] for lab in labels) or 1
    x, rects, cap = 0.0, [], []
    for i, lab in enumerate(labels):
        v = r.totals[lab]
        w = v / gross * 1000
        if v > 0:
            rects.append(f'<rect x="{x:.2f}" y="0" width="{w:.2f}" height="28" '
                         f'style="fill:{_bc(i, len(labels))}"><title>{escape(lab)}: {m(v)}</title></rect>')
        cap.append(f'<div><span class="lbl">{escape(lab)}</span><b class="num">{m0(v)}</b>'
                   f'<small class="num">{v / gross:.0%}</small></div>')
        x += w
    return (f'<svg class="tb" viewBox="0 0 1000 28" preserveAspectRatio="none" role="img" '
            f'aria-label="Aging mix">{"".join(rects)}</svg><div class="cap">{"".join(cap)}</div>')


def trend_chart(trend: list[dict]) -> str:
    pts = [t for t in trend if t["dso"] is not None]
    if len(pts) < 2:
        return '<p class="note">Not enough history for a trend.</p>'
    w, h, left, r_, t_, b_ = 720, 260, 44, 16, 14, 34
    vals = [p["dso"] for p in pts] + [p["dso_countback"] for p in pts]
    top = max(10, (int(max(vals) / 10) + 1) * 10)
    xs = [left + i * (w - left - r_) / (len(pts) - 1) for i in range(len(pts))]

    def y(v: float) -> float:
        return t_ + (1 - v / top) * (h - t_ - b_)

    parts = [f'<svg class="tc" viewBox="0 0 {w} {h}" role="img" aria-label="DSO by month">']
    for k in range(0, top + 1, max(10, top // 5 // 10 * 10)):
        parts.append(f'<line x1="{left}" x2="{w - r_}" y1="{y(k):.1f}" y2="{y(k):.1f}" class="gl"/>'
                     f'<text x="{left - 8}" y="{y(k) + 4:.1f}" text-anchor="end" class="ax">{k}</text>')
    for i, p in enumerate(pts):
        parts.append(f'<text x="{xs[i]:.1f}" y="{h - 12}" text-anchor="middle" class="ax">'
                     f'{date.fromisoformat(p["month"] + "-01").strftime("%b")}</text>')
    for key, cls in (("dso", "l1"), ("dso_countback", "l2")):
        poly = " ".join(f"{xs[i]:.1f},{y(p[key]):.1f}" for i, p in enumerate(pts))
        parts.append(f'<polyline points="{poly}" class="{cls}"/>')
        for i, p in enumerate(pts):
            name = "Standard DSO" if key == "dso" else "Countback DSO"
            parts.append(f'<circle cx="{xs[i]:.1f}" cy="{y(p[key]):.1f}" r="4" class="{cls}d">'
                         f'<title>{p["month"]}: {name} {p[key]:.1f} days</title></circle>')
    parts.append("</svg>")
    return "".join(parts)


def calendar_grid(plan: Plan) -> str:
    start = plan.as_of - timedelta(days=plan.as_of.weekday())
    end = plan.as_of + timedelta(days=plan.rules.horizon_days)
    by_day: dict[date, list] = {}
    for e in plan.events:
        by_day.setdefault(e.day, []).append(e)
    stage_idx = {s.key: i for i, s in enumerate(plan.rules.stages)}
    cells = ['<div class="cal">'] + [f'<div class="dow">{d}</div>' for d in ("Mon", "Tue", "Wed", "Thu", "Fri",
                                                                            "Sat", "Sun")]
    d = start
    while d <= end or d.weekday() != 0:
        evs = by_day.get(d, [])
        cls = "day" + (" today" if d == plan.as_of else "") + (" past" if d < plan.as_of else "")
        chips = []
        for e in evs[:3]:
            k = "review" if e.categories == "review" else f"s{stage_idx.get(e.categories, 0)}"
            label = e.summary.split(": ", 1)[1].split(" (")[0] if ": " in e.summary else e.summary
            if e.categories == "review":
                label = "Send: " + label.split(" to ", 1)[-1]
            chips.append(f'<span class="ev {k}" title="{escape(e.summary)}">{escape(label)}</span>')
        if len(evs) > 3:
            more = "&#10;".join(escape(e.summary) for e in evs[3:])
            chips.append(f'<span class="ev more" title="{more}">+{len(evs) - 3} more</span>')
        cells.append(f'<div class="{cls}"><span class="dn num">{d.day if d.day != 1 else d.strftime("%b 1")}</span>'
                     f'{"".join(chips)}</div>')
        d += timedelta(days=1)
    cells.append("</div>")
    return "".join(cells)


@dataclass
class ReportInputs:
    book: Book
    aging: AgingReport
    trend: list[dict]
    days: dict[str, dict]
    scores: list[dict]
    plan: Plan
    model_meta: dict
    company: str = "Example Supply Co."
    source: str = "synthetic demo data"


def build(x: ReportInputs) -> str:
    r, book, as_of = x.aging, x.book, x.aging.as_of
    dso = dso_standard(book, as_of)
    cb = dso_countback(book, as_of)
    q = cei(book, as_of - timedelta(days=89), as_of)
    gross = sum(r.totals[lab] for lab in r.labels)
    past = gross - r.totals[r.labels[0]]
    rec = r.reconcile
    rec_pill = '<span class="pill good">reconciles</span>' if rec["ok"] else '<span class="pill bad">mismatch</span>'

    # ---- overview --------------------------------------------------------------------------
    top5 = x.scores[:5]
    overview = f"""
<div class="head"><div><h1>Receivables as of {as_of:%B} {as_of.day}, {as_of.year}</h1>
<p class="sub">{len(r.lines)} open invoices across {len(r.by_customer)} customers, aged by {escape(r.basis)} date.
The worklist ranks them by expected shortfall: open balance times the chance it is <em>not</em> paid within 30 days.</p>
</div><span class="tag">{escape(x.source)}</span></div>
<div class="tiles">
 <div class="card lift tile solid"><span class="lbl">Open receivables {info("ar")}</span>
  <span class="big num">{m0(r.totals["total"])}</span><span class="note">{len(r.lines)} invoices</span></div>
 <div class="card lift tile"><span class="lbl">Past due {info("pastdue")}</span>
  <span class="big num">{past / gross if gross else 0:.0%}</span><span class="pill {"bad" if past / max(gross, 1) > .3 else "warn"}">{m0(past)}</span></div>
 <div class="card lift tile"><span class="lbl">DSO, 90-day {info("dso")}</span>
  <span class="big num">{dso["dso"] or 0:.0f}<small> days</small></span><span class="pill flat">countback {cb["dso"]:.0f} days</span></div>
 <div class="card lift tile"><span class="lbl">CEI, last 90 days {info("cei")}</span>
  <span class="big num">{q["cei"] or 0:.0f}<small>%</small></span><span class="pill {"good" if (q["cei"] or 0) >= 80 else "warn"}">100% = all collectible collected</span></div>
</div>
<section class="card panel-card"><div class="row-head"><h2>Aging mix {info("buckets")}</h2>{legend(r.labels)}</div>
{total_bar(r)}</section>
<div class="grid2">
<section class="card panel-card solid-read"><div class="row-head"><h2>Reconcile check {info("rec")}</h2>{rec_pill}</div>
<table><tbody>
<tr><td>Invoices issued</td><td class="n num">{m(rec["invoiced"])}</td></tr>
<tr><td>less payments received</td><td class="n num">{m(-rec["payments"])}</td></tr>
<tr><td>less credit memos</td><td class="n num">{m(-rec["credits"])}</td></tr>
<tr class="total"><td>Expected open balance</td><td class="n num">{m(rec["expected_open"])}</td></tr>
<tr><td>Open invoice balances</td><td class="n num">{m(rec["open_invoice_balance"])}</td></tr>
<tr><td>less unapplied credits</td><td class="n num">{m(-rec["unapplied_credit"])}</td></tr>
<tr class="total"><td>Aging total</td><td class="n num">{m(rec["aging_total"])}</td></tr>
</tbody></table></section>
<section class="card panel-card solid-read"><h2>Chase first {info("risk")}</h2>
<table><thead><tr><th>Customer</th><th>Invoice</th><th class="n">Open</th><th class="n">P(paid 30d)</th></tr></thead><tbody>
{"".join(f'<tr><td>{escape(s["customer"])}</td><td class="num">{escape(s["invoice_id"])}</td><td class="n num">{m(s["open"])}</td><td class="n num">{s["p_paid_30d"]:.0%}</td></tr>' for s in top5)}
</tbody></table><p class="hint">Full list in Worklist.</p></section>
</div>"""

    # ---- aging -------------------------------------------------------------------------------
    cols = [*r.labels, "unapplied", "total"]
    aging_rows = "".join(
        f'<tr><td>{escape(c)}</td>' + "".join(f'<td class="n num">{m(row[k]) if row[k] else "-"}</td>' for k in cols)
        + "</tr>" for c, row in sorted(r.by_customer.items(), key=lambda t: -t[1]["total"]))
    aging_view = f"""
<div class="head"><div><h1>Aging by customer</h1><p class="sub">Each bar is one customer's open invoices split by
days past {"due date" if r.basis == "due" else "invoice date"}. Bars share one scale, so length is the size of the balance.</p></div>
<span class="tag">as of {as_of.isoformat()}</span></div>
<section class="card panel-card"><div class="row-head"><h2>Open balance by bucket {info("buckets")}</h2>{legend(r.labels)}</div>
{stacked_bars(r)}<p class="hint">Hover a segment for its amount.</p></section>
<section class="card panel-card solid-read"><h2>Aging table</h2><div class="scroll"><table class="wide">
<thead><tr><th>Customer</th>{"".join(f'<th class="n">{escape(k)}</th>' for k in cols)}</tr></thead><tbody>{aging_rows}
<tr class="total"><td>Total</td>{"".join(f'<td class="n num">{m(r.totals[k])}</td>' for k in cols)}</tr></tbody></table></div></section>
<section class="card panel-card solid-read"><h2>Days to pay {info("dtp")}</h2><div class="scroll"><table class="wide">
<thead><tr><th>Customer</th><th class="n">Paid</th><th class="n">Open</th><th class="n">Avg days to pay</th><th class="n">Avg days late</th><th class="n">Paid late</th></tr></thead><tbody>
{"".join(f'<tr><td>{escape(c)}</td><td class="n num">{d["paid"]}</td><td class="n num">{d["open"]}</td><td class="n num">{_f(d["avg_days_to_pay"])}</td><td class="n num">{_f(d["avg_days_late"], True)}</td><td class="n num">{_p(d["share_late"])}</td></tr>' for c, d in sorted(x.days.items(), key=lambda t: -(t[1]["avg_days_late"] or -999)))}
</tbody></table></div></section>"""

    # ---- trend -------------------------------------------------------------------------------
    trend_rows = "".join(
        f'<tr><td class="num">{t["month"]}</td><td class="n num">{m0(t["ar"])}</td><td class="n num">{m0(t["sales"])}</td>'
        f'<td class="n num">{t["past_due_share"]:.0%}</td><td class="n num">{_f(t["dso"])}</td>'
        f'<td class="n num">{_f(t["dso_countback"])}</td><td class="n num">{_f(t["cei"])}</td></tr>' for t in x.trend)
    trend_view = f"""
<div class="head"><div><h1>DSO trend</h1><p class="sub">Days sales outstanding at each month end, two ways. A rising line means
cash is taking longer to come in.</p></div><span class="tag">last {len(x.trend)} months</span></div>
<section class="card panel-card"><div class="row-head"><h2>Days sales outstanding {info("dso")}</h2>
<div class="legend"><span><i class="sw" style="--c:var(--me)"></i>Standard (90-day)</span><span><i class="sw" style="--c:var(--ink)"></i>Countback {info("countback")}</span></div></div>
{trend_chart(x.trend)}</section>
<section class="card panel-card solid-read"><h2>By month</h2><div class="scroll"><table class="wide">
<thead><tr><th>Month</th><th class="n">A/R at month end</th><th class="n">Invoiced</th><th class="n">Past due</th><th class="n">DSO</th><th class="n">Countback</th><th class="n">CEI % {info("cei")}</th></tr></thead>
<tbody>{trend_rows}</tbody></table></div></section>"""

    # ---- worklist ----------------------------------------------------------------------------
    def reasons(s: dict) -> str:
        return " ".join(f'<span class="pill {"good" if rr["direction"] == "raises" else "bad"}" '
                        f'title="{rr["contribution"]:+.2f} log-odds">{escape(rr["text"])}</span>' for rr in s["reasons"])

    disputed_pill = ' <span class="pill warn">disputed</span>'
    work_rows = "".join(
        f'<tr><td class="num">{s["rank"]}</td><td>{escape(s["customer"])}{disputed_pill if s["disputed"] else ""}</td>'
        f'<td class="num">{escape(s["invoice_id"])}</td><td class="n num">{s["days_past_due"]}</td><td class="n num">{m(s["open"])}</td>'
        f'<td class="n"><span class="pb"><i style="width:{s["p_paid_30d"] * 100:.0f}%"></i></span> <span class="num">{s["p_paid_30d"]:.0%}</span></td>'
        f'<td class="n num">{m(s["at_risk"])}</td><td class="why">{reasons(s)}</td></tr>' for s in x.scores)
    mm = x.model_meta
    work_view = f"""
<div class="head"><div><h1>Collections worklist</h1><p class="sub">Every open invoice with its chance of being paid in full
within 30 days, ranked by expected shortfall. Green reasons raise that chance, red ones lower it.</p></div>
<span class="tag">model trained on {mm.get("n_fit", 0) + mm.get("n_calibrate", 0)} snapshots</span></div>
<section class="card panel-card solid-read"><div class="row-head"><h2>Ranked by expected shortfall {info("risk")}</h2>
<span class="pill flat">P(paid 30d) {info("prop")}</span></div><div class="scroll"><table class="wide work">
<thead><tr><th>#</th><th>Customer</th><th>Invoice</th><th class="n">Days past due</th><th class="n">Open</th><th class="n">P(paid 30d)</th><th class="n">At risk</th><th>Top reasons</th></tr></thead>
<tbody>{work_rows}</tbody></table></div></section>"""

    # ---- dunning -----------------------------------------------------------------------------
    p = x.plan
    draft_rows = "".join(
        f'<tr><td>{escape(d.customer)}</td><td>{escape(d.stage.name)}</td><td class="n num">{len(d.items)}</td>'
        f'<td class="n num">{m(d.total)}</td><td class="num">{escape(d.filename)}</td><td>{escape(d.escalation) or "-"}</td></tr>'
        for d in p.drafts)
    hold_rows = "".join(
        f'<tr><td>{escape(it.customer)}</td><td class="num">{escape(it.invoice_id)}</td><td class="n num">{it.days_past_due}</td>'
        f'<td class="n num">{m(it.open)}</td><td>{escape(reason)}</td></tr>' for it, reason in p.held) or \
        '<tr><td colspan="5">Nothing on hold.</td></tr>'
    stage_legend = '<div class="legend">' + "".join(
        f'<span><i class="sw ev-s{i}"></i>{escape(s.name)} ({s.offset:+d}d)</span>' for i, s in enumerate(p.rules.stages)
    ) + '<span><i class="sw ev-review"></i>Review drafts</span></div>'
    dunning_view = f"""
<div class="head"><div><h1>Dunning calendar</h1><p class="sub">Reminder stages fall on fixed days around each due date.
Today's drafts are written to files for you to review; the calendar shows the follow-ups coming up in the next
{p.rules.horizon_days} days. Nothing is sent.</p></div><span class="tag">{len(p.events)} follow-ups</span></div>
<section class="card panel-card"><div class="row-head"><h2>Next {p.rules.horizon_days} days {info("dun")}</h2>{stage_legend}</div>
<div class="scroll">{calendar_grid(p)}</div></section>
<section class="card panel-card solid-read"><h2>Drafts written today</h2><div class="scroll"><table class="wide">
<thead><tr><th>Customer</th><th>Stage</th><th class="n">Invoices</th><th class="n">Balance</th><th>File</th><th>Escalation</th></tr></thead>
<tbody>{draft_rows or '<tr><td colspan="6">No drafts due.</td></tr>'}</tbody></table></div></section>
<section class="card panel-card solid-read"><h2>Hold list {info("hold")}</h2><div class="scroll"><table class="wide">
<thead><tr><th>Customer</th><th>Invoice</th><th class="n">Days past due</th><th class="n">Open</th><th>Reason</th></tr></thead>
<tbody>{hold_rows}</tbody></table></div></section>
<section class="card panel-card solid-read notice"><h2>Not legal advice</h2><p>{escape(DISCLAIMER)}</p></section>"""

    # ---- method ------------------------------------------------------------------------------
    method_view = f"""
<div class="head"><div><h1>How the numbers are made</h1><p class="sub">Plain formulas. Every figure on this page can be
recomputed from the aging CSV and the invoice and payment files.</p></div></div>
<div class="grid2">
<section class="card panel-card solid-read"><h2>Payment application</h2><ol class="steps">
<li>Money is applied in date order. A payment or credit memo pays the invoices it names first.</li>
<li>The rest pays the customer's open invoices oldest due date first (FIFO), skipping disputed ones.</li>
<li>Anything left is an unapplied credit, shown as its own negative column.</li></ol></section>
<section class="card panel-card solid-read"><h2>Aging and reconcile</h2><p>Days = as-of date minus due date (or invoice date).
Buckets: current is 0 days or fewer, then {", ".join(r.labels[1:-1])}, and {r.labels[-1]} means more than {r.labels[-1][:-1]} days.</p>
<pre>aging total = open invoice balances - unapplied credits
            = invoices - payments - credit memos</pre></section>
<section class="card panel-card solid-read"><h2>DSO, two ways</h2>
<pre>standard  = ending A/R / credit sales in last 90 days * 90
countback = walk back month by month, subtracting each month's
            sales from ending A/R; full months add all their days,
            the last month adds days * (A/R left / its sales)</pre>
<p>Standard DSO swings when sales swing. Countback ties the receivable to the sales that created it, so a strong month does not make collections look better.</p></section>
<section class="card panel-card solid-read"><h2>CEI and days to pay</h2>
<pre>CEI = (begin A/R + sales - end A/R)
    / (begin A/R + sales - end current A/R) * 100</pre>
<p>Current A/R is the part not yet past due. 100% means everything collectible in the period was collected.
Days to pay is payment date minus invoice date, for fully paid invoices; days late is payment date minus due date.</p></section>
<section class="card panel-card solid-read"><h2>Propensity score</h2><p>Logistic regression on twelve features (days until due and days overdue as hinge pieces,
average and recent days late, share paid late, partial payments, share already paid, size vs usual, seasonal lateness,
history length, month), then Platt scaling on a later slice of history. Each reason is a feature's weight times its
standardised value, in log-odds; with the base term they add up to the score.</p></section>
<section class="card panel-card solid-read"><h2>Limits</h2><ol class="steps"><li>Trained and tested on synthetic data written by the same author as the model.</li>
<li>Single currency. QuickBooks-shaped layouts are approximate.</li><li>Not legal or accounting advice.</li></ol></section>
</div>"""

    views = {"overview": ("Overview", overview), "aging": ("Aging", aging_view), "trend": ("DSO trend", trend_view),
             "worklist": ("Worklist", work_view), "dunning": ("Dunning", dunning_view), "method": ("Method", method_view)}
    stage_html = "".join(f'<div class="view" data-view="{k}"{" hidden" if i else ""}>{v}</div>'
                         for i, (k, (_, v)) in enumerate(views.items()))
    dock = "".join(f'<button type="button" data-view="{k}">{escape(lbl)}</button>' for k, (lbl, _) in views.items())
    shell = resources.files("ar_aging").joinpath("report_shell.html").read_text(encoding="utf-8")
    initials = "".join(w[0] for w in x.company.split()[:2]).upper()
    return (shell.replace("{{TITLE}}", "AR Aging Report")
            .replace("{{INITIALS}}", escape(initials))
            .replace("{{COMPANY}}", escape(x.company))
            .replace("{{MID}}", f"Receivables, collections and follow-ups as of {as_of.isoformat()}")
            .replace("{{CHIP}}", escape(x.source))
            .replace("{{STAGE}}", stage_html)
            .replace("{{DOCK}}", dock))


def _f(v: float | None, signed: bool = False) -> str:
    if v is None:
        return "-"
    return f"{v:+.1f}" if signed else f"{v:.1f}"


def _p(v: float | None) -> str:
    return "-" if v is None else f"{v:.0%}"
