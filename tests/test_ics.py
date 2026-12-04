from datetime import date

from ar_aging.ics import Event, calendar, escape_text, fold


def test_fold_respects_75_octets_and_multibyte():
    line = "DESCRIPTION:" + "Café € " * 60
    folded = fold(line)
    for part in folded.split("\r\n"):
        assert len(part.encode("utf-8")) <= 75
    assert folded.replace("\r\n ", "") == line  # unfolding restores it


def test_calendar_is_valid_ics():
    events = [Event(f"e{i}@ar-aging", date(2026, 12, i + 1), "Final notice: Very Long Customer Name Holdings "
                    f"INV-{i} ($12,345.67, P(paid 30d) 12%)", "line one\nline two; with, punctuation \\ " * 5,
                    "final") for i in range(5)]
    text = calendar(events, date(2026, 11, 30))
    raw = text.encode("utf-8")
    assert raw.endswith(b"\r\n")
    assert b"\n" not in raw.replace(b"\r\n", b"")  # no bare LF
    assert b"\r" not in raw.replace(b"\r\n", b"")  # no bare CR
    lines = raw.split(b"\r\n")[:-1]
    assert all(len(ln) <= 75 for ln in lines)
    assert lines[0] == b"BEGIN:VCALENDAR" and lines[-1] == b"END:VCALENDAR"
    assert text.count("BEGIN:VEVENT") == text.count("END:VEVENT") == 5
    unfolded = text.replace("\r\n ", "")
    for key in ("UID:", "DTSTAMP:", "DTSTART;VALUE=DATE:", "SUMMARY:"):
        assert unfolded.count("\r\n" + key) == 5
    assert "DTSTART;VALUE=DATE:20261201" in unfolded and "VERSION:2.0" in unfolded


def test_escape_text():
    backslash = chr(92)
    assert escape_text("a,b;c" + backslash + "d\ne") == r"a\,b\;c\\d\ne"


def test_dunning_ics_file(tmp_path, demo):
    from ar_aging.dunning import load_rules, plan, write

    _, b = demo
    paths = write(plan(b, load_rules()), tmp_path)
    raw = paths["ics"].read_bytes()
    assert all(len(ln) <= 75 for ln in raw.split(b"\r\n"))
    assert b"\n" not in raw.replace(b"\r\n", b"")
