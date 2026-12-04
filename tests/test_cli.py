import json

from ar_aging.cli import main
from ar_aging.evaluate import run


def test_cli_end_to_end(tmp_path, capsys):
    data = tmp_path / "data"
    assert main(["generate", "--out", str(data), "--months", "12"]) == 0
    assert main(["age", "--data", str(data), "--out", str(tmp_path / "aging"), "--no-xlsx"]) == 0
    assert "OK" in capsys.readouterr().out
    assert json.loads((tmp_path / "aging" / "aging.json").read_text())["reconcile"]["ok"] is True
    assert main(["age", "--data", str(data), "--basis", "invoice", "--buckets", "15,45"]) == 0
    assert main(["metrics", "--data", str(data), "--out", str(tmp_path / "m")]) == 0
    assert main(["score", "--data", str(data), "--out", str(tmp_path / "s"), "--model", str(tmp_path / "m.json")]) == 0
    assert main(["dunning", "--data", str(data), "--out", str(tmp_path / "d")]) == 0
    out = capsys.readouterr().out
    assert "nothing was sent" in out and "Not legal advice" in out
    assert (tmp_path / "d" / "followups.ics").exists()
    assert main(["report", "--data", str(data), "--out", str(tmp_path / "r.html")]) == 0
    html = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert html.count("<svg") > 10 and 'data-view="dunning"' in html and "http" not in html.split("<body>")[1]
    assert main(["age", "--qb", str(data / "qb_aging_detail.csv")]) == 0


def test_cli_errors(tmp_path, capsys):
    assert main(["age", "--invoices", str(tmp_path / "missing.csv")]) == 1


def test_xlsx_written_when_openpyxl_present(tmp_path):
    import importlib.util

    data = tmp_path / "data"
    main(["generate", "--out", str(data), "--months", "6"])
    main(["age", "--data", str(data), "--out", str(tmp_path / "a")])
    assert (tmp_path / "a" / "aging.xlsx").exists() == (importlib.util.find_spec("openpyxl") is not None)


def test_eval_runs_without_sklearn():
    r = run(seed=2, with_sklearn=False)
    assert not r["sklearn_ran"] and r["n_test"] > 50
    model_auc = r["results"]["Propensity model (logistic + Platt, this repo)"]["auc"]
    assert 0.5 < model_auc <= 1.0
