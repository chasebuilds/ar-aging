"""Minimal RFC 5545 calendar writer: CRLF line endings, lines folded at 75 octets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta


def escape_text(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def fold(line: str, limit: int = 75) -> str:
    """Fold one content line so no physical line exceeds `limit` octets of UTF-8.

    Continuation lines start with a single space, which counts toward their length. Multi-byte
    characters are never split.
    """
    out, cur, size = [], "", 0
    for ch in line:
        n = len(ch.encode("utf-8"))
        cap = limit if not out else limit - 1
        if size + n > cap:
            out.append(cur)
            cur, size = "", 0
        cur += ch
        size += n
    out.append(cur)
    return "\r\n ".join(out)


@dataclass
class Event:
    uid: str
    day: date
    summary: str
    description: str = ""
    categories: str = ""


def calendar(events: list[Event], stamp: date, name: str = "AR follow-ups") -> str:
    """All-day VEVENTs. DTSTAMP is fixed to `stamp` so the output is deterministic."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//chasebuilds//ar-aging//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{escape_text(name)}"]
    ts = stamp.strftime("%Y%m%dT000000Z")
    for e in events:
        lines += [
            "BEGIN:VEVENT",
            f"UID:{e.uid}",
            f"DTSTAMP:{ts}",
            f"DTSTART;VALUE=DATE:{e.day.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(e.day + timedelta(days=1)).strftime('%Y%m%d')}",
            f"SUMMARY:{escape_text(e.summary)}",
        ]
        if e.description:
            lines.append(f"DESCRIPTION:{escape_text(e.description)}")
        if e.categories:
            lines.append(f"CATEGORIES:{escape_text(e.categories)}")
        lines += ["TRANSP:TRANSPARENT", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "".join(fold(ln) + "\r\n" for ln in lines)
