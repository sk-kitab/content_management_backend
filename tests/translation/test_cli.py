import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "indic_pilot", Path(__file__).resolve().parents[2] / "migrations" / "indic_pilot.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


def test_parse_args_defaults():
    a = cli.parse_args([])
    assert a.langs == "tamil,marathi" and a.books == 10 and a.compare_books == 3
    assert a.routes == "A,B,C" and a.max_usd == 100.0 and not a.dry_run


def test_parse_args_rejects_unknown_language():
    import pytest
    with pytest.raises(SystemExit):
        cli.main(["--langs", "klingon", "--dry-run"])


def test_merge_cost_accumulates(tmp_path):
    p = tmp_path / "cost.json"
    row = {"usd": 1.0, "input_tokens": 10, "output_tokens": 5, "seconds": 2.0, "calls": 1}
    cli.merge_cost(p, {"A": row})
    total = cli.merge_cost(p, {"A": row, "B": row})
    assert total["A"]["usd"] == 2.0 and total["A"]["calls"] == 2 and total["B"]["calls"] == 1
    assert json.loads(p.read_text())["A"]["input_tokens"] == 20
