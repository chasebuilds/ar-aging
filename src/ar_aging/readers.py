"""Read invoice and payment exports.

Three layouts are recognised:
  generic          any CSV with a header row. Columns are found by name (see SYNONYMS); a mapping
                   override such as `id=Invoice #,amount=Total` wins over detection.
  qb_aging_detail  shaped like an "A/R Aging Detail" export: title block, then Date, Transaction Type,
                   Num, Customer, Due Date, Amount, Open Balance, grouped by past-due section.
  qb_invoice_list  shaped like an "Invoice List" export: Date, Num, Customer, Due Date, Amount, Open Balance.

The two QuickBooks-shaped readers follow the column names in public help pages. They are approximate,
not tested against real exports, and an exported report may differ by version, region and settings.
Those reports hold open balances, not payment history: money already received on an invoice is
recorded as one synthetic payment (id "prior-<invoice>") dated the report date, and an unapplied
payment or credit memo row stays unapplied rather than being spread over open invoices.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from .core import CREDIT, PAYMENT, Invoice, Txn, to_cents

DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y", "%d/%m/%y", "%Y/%m/%d", "%d-%b-%Y", "%b %d, %Y",
                "%d.%m.%Y"]

INVOICE_FIELDS = {
    "id": ["invoice id", "invoice no", "invoice number", "invoice num", "invoice", "inv", "inv no", "num", "number",
           "doc number", "document number", "id"],
    "customer": ["customer", "customer name", "client", "client name", "name", "account", "account name", "bill to"],
    "date": ["invoice date", "date", "txn date", "transaction date", "issue date", "issued", "created"],
    "due": ["due date", "due", "payment due", "date due"],
    "amount": ["amount", "total", "invoice amount", "invoice total", "original amount", "amount due"],
    "email": ["email", "customer email", "e mail", "billing email"],
    "disputed": ["disputed", "dispute", "in dispute"],
    "type": ["type", "transaction type", "kind", "txn type"],
    "reference": ["reference", "applied to", "apply to", "ref", "invoice ref"],
}
PAYMENT_FIELDS = {
    "id": ["txn id", "payment id", "payment no", "payment number", "transaction id", "id", "num", "number",
           "ref no", "receipt"],
    "customer": INVOICE_FIELDS["customer"],
    "date": ["payment date", "date", "received", "date received", "txn date", "transaction date"],
    "amount": ["amount", "payment amount", "amount received", "total", "paid"],
    "type": ["type", "transaction type", "kind", "txn type"],
    "reference": ["reference", "applied to", "apply to", "invoice", "invoice id", "invoice no", "invoice number",
                  "invoice ref", "ref", "memo"],
}
REQUIRED = {"invoices": ["id", "customer", "date", "amount"], "payments": ["customer", "date", "amount"]}
CREDIT_WORDS = ("credit", "credit memo", "cm", "refund credit", "adjustment")
PAYMENT_WORDS = ("payment", "pmt", "receipt", "received")


def norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", h.lower().replace("#", " no ")).strip()


@dataclass
class Layout:
    kind: str  # invoices | payments | qb_aging_detail | qb_invoice_list
    columns: dict[str, str] = field(default_factory=dict)
    header_row: int = 0
    date_format: str | None = None
    report_date: date | None = None


def parse_mapping(text: str | None) -> dict[str, str]:
    """'id=Invoice #,amount=Total' -> {'id': 'Invoice #', 'amount': 'Total'}"""
    if not text:
        return {}
    out = {}
    for part in text.split(","):
        if "=" not in part:
            raise ValueError(f"mapping entries look like field=Column, got {part!r}")
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _find_header(rows: list[list[str]]) -> int:
    for i, r in enumerate(rows[:30]):
        cells = [norm(c) for c in r if c.strip()]
        if len(cells) >= 3 and any("date" in c for c in cells) and any("amount" in c or "total" in c or
                                                                       "balance" in c for c in cells):
            return i
    return 0


def _match(header: list[str], fields: dict[str, list[str]], override: dict[str, str]) -> dict[str, str]:
    normed = {norm(h): h for h in header if h.strip()}
    cols: dict[str, str] = {}
    used: set[str] = set()
    for f, col in override.items():
        if col in header:
            cols[f] = col
        elif col.isdigit() and int(col) < len(header):
            cols[f] = header[int(col)]
        elif norm(col) in normed:
            cols[f] = normed[norm(col)]
        else:
            raise ValueError(f"mapping {f}={col!r}: no such column in {header}")
        used.add(cols[f])
    for f, names in fields.items():
        if f in cols:
            continue
        for n in names:
            h = normed.get(n)
            if h and h not in used:
                cols[f] = h
                used.add(h)
                break
    return cols


def detect(rows: list[list[str]], override: dict[str, str] | None = None, kind: str | None = None) -> Layout:
    """Work out the layout of a CSV given as rows of cells."""
    override = override or {}
    h = _find_header(rows)
    header = [c.strip() for c in rows[h]] if rows else []
    hn = {norm(c) for c in header}
    title = " ".join(norm(" ".join(r)) for r in rows[:h])
    report_date = None
    m = re.search(r"as of ([A-Za-z]+ \d{1,2}, \d{4})", " ".join(" ".join(r) for r in rows[:h]), re.I)
    if m:
        report_date = datetime.strptime(m.group(1), "%B %d, %Y").date()
    if kind is None:
        if "transaction type" in hn and "open balance" in hn:
            kind = "qb_aging_detail"
        elif "open balance" in hn and "num" in hn:
            kind = "qb_invoice_list"
        elif "aging" in title and "open balance" in hn:
            kind = "qb_aging_detail"
        elif hn & {"due date", "due", "payment due", "date due"}:
            kind = "invoices"
        else:
            kind = "payments"
    if kind in ("qb_aging_detail", "qb_invoice_list"):
        fields = {"date": ["date"], "type": ["transaction type"], "id": ["num"], "customer": ["customer", "name"],
                  "due": ["due date"], "amount": ["amount"], "open": ["open balance"]}
    else:
        fields = INVOICE_FIELDS if kind == "invoices" else PAYMENT_FIELDS
    cols = _match(header, fields, override)
    need = REQUIRED.get(kind, ["id", "customer", "date", "amount", "open"])
    missing = [f for f in need if f not in cols]
    if missing:
        raise ValueError(f"could not find column(s) {missing} for a {kind} file; header was {header}. "
                         f"Pass a mapping like --inv-map {missing[0]}=<Column>")
    return Layout(kind, cols, h, report_date=report_date)


def detect_date_format(values: list[str]) -> str:
    vals = [v.strip() for v in values if v and v.strip()]
    for fmt in DATE_FORMATS:
        try:
            for v in vals:
                datetime.strptime(v, fmt)
            return fmt
        except ValueError:
            continue
    raise ValueError(f"unrecognised date format, e.g. {vals[:3]}; pass --date-format")


def _cell(row: list[str], header: list[str], col: str | None) -> str:
    if col is None:
        return ""
    i = header.index(col)
    return row[i].strip() if i < len(row) else ""


def _truthy(s: str) -> bool:
    return norm(s) in {"yes", "y", "true", "1", "disputed", "x"}


def read_rows(path: str | Path) -> list[list[str]]:
    data = Path(path).read_bytes().decode("utf-8-sig")
    sample = data[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [r for r in csv.reader(io.StringIO(data), dialect)]


def parse(rows: list[list[str]], layout: Layout, date_format: str | None = None,
          report_date: date | None = None) -> tuple[list[Invoice], list[Txn]]:
    header = [c.strip() for c in rows[layout.header_row]]
    body = [r for r in rows[layout.header_row + 1:] if any(c.strip() for c in r)]
    c = layout.columns
    date_cols = [c[k] for k in ("date", "due") if k in c]
    if layout.kind.startswith("qb_"):
        body = [r for r in body if _cell(r, header, c.get("date")) and _cell(r, header, c.get("id"))]
    fmt = date_format or detect_date_format([_cell(r, header, col) for r in body for col in date_cols])
    layout.date_format = fmt

    def d(s: str) -> date:
        return datetime.strptime(s, fmt).date()

    invoices: list[Invoice] = []
    txns: list[Txn] = []
    if layout.kind.startswith("qb_"):
        rd = report_date or layout.report_date
        parsed = []
        for r in body:
            parsed.append({k: _cell(r, header, v) for k, v in c.items()})
        if rd is None:
            rd = max(d(p["date"]) for p in parsed)
        for p in parsed:
            kind = norm(p.get("type") or "invoice")
            open_c = to_cents(p["open"]) if p.get("open") else 0
            if kind in ("invoice", "") or (layout.kind == "qb_invoice_list"):
                amt = to_cents(p["amount"])
                inv = Invoice(p["id"], p["customer"], d(p["date"]), d(p["due"]) if p.get("due") else d(p["date"]),
                              amt)
                invoices.append(inv)
                if 0 <= open_c < amt:
                    txns.append(Txn(f"prior-{inv.id}", inv.customer, max(rd, inv.date), amt - open_c, PAYMENT,
                                    (inv.id,)))
            elif open_c < 0:
                k = CREDIT if "credit" in kind else PAYMENT
                txns.append(Txn(p["id"], p["customer"], d(p["date"]), -open_c, k, (), auto_apply=False))
        return invoices, txns

    for n, r in enumerate(body, 1):
        g = {k: _cell(r, header, v) for k, v in c.items()}
        typ = norm(g.get("type", ""))
        amount = to_cents(g["amount"])
        is_txn = layout.kind == "payments" or (typ and any(typ.startswith(w) for w in CREDIT_WORDS + PAYMENT_WORDS))
        if not is_txn and typ and typ not in ("invoice", "inv", "bill", "sale"):
            raise ValueError(f"row {n}: unknown type {g.get('type')!r}")
        if is_txn:
            kind = CREDIT if typ and any(typ.startswith(w) for w in CREDIT_WORDS) else PAYMENT
            refs = tuple(x.strip() for x in re.split(r"[;|]", g.get("reference", "")) if x.strip())
            tid = g.get("id") or f"row-{n}"
            txns.append(Txn(tid, g["customer"], d(g["date"]), abs(amount), kind, refs))
        else:
            due = d(g["due"]) if g.get("due") else d(g["date"])
            invoices.append(Invoice(g["id"], g["customer"], d(g["date"]), due, amount,
                                    _truthy(g.get("disputed", "")), g.get("email", "")))
    return invoices, txns


def read_file(path: str | Path, mapping: str | dict | None = None, date_format: str | None = None,
              kind: str | None = None, report_date: date | None = None) -> tuple[list[Invoice], list[Txn], Layout]:
    rows = read_rows(path)
    if not rows:
        raise ValueError(f"{path}: empty file")
    override = parse_mapping(mapping) if isinstance(mapping, str) or mapping is None else mapping
    layout = detect(rows, override, kind)
    inv, tx = parse(rows, layout, date_format, report_date)
    return inv, tx, layout
