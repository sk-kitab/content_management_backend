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


def test_cost_persisted_when_run_pilot_raises(tmp_path, monkeypatch):
    from source.services.translation.llm import GEMINI_MODEL

    book = cli.sources.Book(linear_id="x", title="One", author=None, slug="one", rating_count=1,
                            average_rating=None, pdf_path=None, chapters=[])

    async def fake_load(args):
        return [book], []

    def fake_run_pilot(llm, store, books, langs, *a, **k):
        llm.meter.add("A:tamil:one:one", GEMINI_MODEL, 100, 50, 1.0)
        raise RuntimeError("boom")

    monkeypatch.setattr(cli, "_load", fake_load)
    monkeypatch.setattr(cli.pilot, "run_pilot", fake_run_pilot)
    import pytest
    with pytest.raises(RuntimeError, match="boom"):
        cli.main(["--langs", "tamil", "--routes", "A", "--out", str(tmp_path)])
    saved = json.loads((tmp_path / "cost.json").read_text())
    assert saved["A"]["calls"] == 1 and saved["A"]["input_tokens"] == 100 and saved["A"]["usd"] > 0
    by_tag = json.loads((tmp_path / "cost_by_tag.json").read_text())
    assert by_tag["A:tamil:one:one"]["calls"] == 1 and by_tag["A:tamil:one:one"]["usd"] > 0


def test_dry_run_prints_chapter_kind_counts_per_book(tmp_path, monkeypatch, capsys):
    chapters = [{"chapter": "1", "title": "What you'll learn", "content": "a"},
                {"chapter": "2", "title": "Key Idea 1 of 2: A", "content": "b"},
                {"chapter": "3", "title": "Key Idea 2 of 2: B", "content": "c"},
                {"chapter": "4", "title": "Final Summary", "content": "d"},
                {"chapter": "5", "title": "Epilogue", "content": "e"}]
    book = cli.sources.Book(linear_id="x", title="One", author=None, slug="one", rating_count=1,
                            average_rating=None, pdf_path=None, chapters=chapters)

    async def fake_load(args):
        return [book], []

    def no_pdf(b, d):
        raise FileNotFoundError("none")

    monkeypatch.setattr(cli, "_load", fake_load)
    monkeypatch.setattr(cli.sources, "fetch_book_text", no_pdf)
    assert cli.main(["--langs", "tamil", "--books", "1", "--compare-books", "1", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "5 chapters" in out and "key_idea=2" in out and "learn=1" in out
    assert "final=1" in out and "other=1" in out
