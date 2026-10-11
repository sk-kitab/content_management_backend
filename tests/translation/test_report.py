import json

from source.services.translation import pilot, report
from source.services.translation.languages import get
from tests.translation.test_pilot import _book, _llm

TA = get("tamil")


def _run(tmp_path):
    store = pilot.Store(tmp_path)
    books = [_book("one", "SUM-1"), _book("two", "SUM-2")]
    res = pilot.run_pilot(_llm(), store, books, [TA], compare_n=1, routes={"A", "B", "C"},
                          book_text_fn=lambda b: "english book text " * 50, workers=1)
    medians = pilot.finalize_lengths(store, [TA], books)
    return store, books, res, medians


def test_build_report_has_every_section(tmp_path):
    store, books, res, medians = _run(tmp_path)
    rep = report.build_report(store, books, [TA], res, medians, hindi_ratios=[1.1, 1.3],
                              cost_by_route={"A": {"usd": 1.0, "input_tokens": 1, "output_tokens": 1, "seconds": 60, "calls": 1}},
                              judge_model="gemini-2.5-pro", same_model_judge=True)
    assert set(rep) >= {"judge_model", "same_model_judge", "overview", "books", "comparison",
                        "cost_by_route", "calibration", "reliability", "failures", "swaps"}
    ov = rep["overview"]["tamil"]
    assert ov["books"] == 2 and ov["checks_passed"] == 2
    assert rep["comparison"]["tamil"]["pairs"]["A-B"]["overall"] == {"A": 0, "B": 0, "tie": 1}
    assert rep["calibration"]["hindi_reference"]["median"] == 1.2
    json.dumps(rep, ensure_ascii=False)


def test_render_html_escapes_and_labels_same_model_judge(tmp_path):
    store, books, res, medians = _run(tmp_path)
    res.failures.append({"step": "A", "lang": "tamil", "slug": "x", "error": "<script>alert(1)</script>"})
    rep = report.build_report(store, books, [TA], res, medians, [], {}, "gemini-2.5-pro", True)
    html = report.render_html(rep)
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert "same-model judge" in html
    for heading in ("Overview", "Per book", "Route comparison", "Calibration", "Judge reliability", "Failures"):
        assert heading in html


def test_write_report_creates_files(tmp_path):
    store, books, res, medians = _run(tmp_path)
    rep = report.build_report(store, books, [TA], res, medians, [], {}, "claude-opus-5-5", False)
    j, h = report.write_report(store, rep)
    assert j.exists() and h.exists() and h.read_text().startswith("<!doctype html>")


def _build(store, books, res, medians, **kw):
    return report.build_report(store, books, [TA], res, medians, [], {}, "gemini-2.5-pro", True, **kw)


def test_cost_per_output_means_usd_per_book_language_over_comparison_books(tmp_path):
    store, books, res, medians = _run(tmp_path)
    row = lambda usd: {"input_tokens": 0, "output_tokens": 0, "usd": usd, "seconds": 0.0, "calls": 1}
    by_tag = {"A:translate:tamil:one": row(1.0), "judge:A:tamil:one": row(0.5),
              "B:book:tamil:one": row(4.0), "judge:B:tamil:one": row(1.0),
              "C:summarise:tamil:one": row(2.0), "judge:cmp:tamil:one": row(9.0),
              "A:translate:tamil:two": row(100.0)}      # book two is not a comparison book
    rep = _build(store, books, res, medians, cost_by_tag=by_tag)
    assert rep["cost_per_output"] == {"A": 1.5, "B": 5.0, "C": 2.0}
    html = report.render_html(rep)
    assert "USD per book×language, comparison books" in html
    assert _build(store, books, res, medians)["cost_per_output"] == {}


def test_coverage_is_labelled_as_favouring_route_a(tmp_path):
    store, books, res, medians = _run(tmp_path)
    html = report.render_html(_build(store, books, res, medians))
    assert "favours route A by construction" in html


def test_route_check_summary_counts_hard_failures(tmp_path):
    store, books, res, medians = _run(tmp_path)
    store.write("tamil", "one", "B.checks.json", {"results": [
        {"name": "structure", "passed": False, "value": 1, "threshold": 0, "detail": [], "hard": True},
        {"name": "punctuation", "passed": False, "value": 1, "threshold": 0, "detail": {}, "hard": False}]})
    rep = _build(store, books, res, medians)
    summary = rep["comparison"]["tamil"]["route_checks"]
    assert summary["B"] == {"checked": 1, "passed": 0, "failed_checks": {"structure": 1}}
    assert summary["C"]["checked"] == 1 and summary["C"]["passed"] == 1
    html = report.render_html(rep)
    assert "Route checks" in html and "structure" in html


def test_partial_run_banner_on_budget_hit_or_missing_books(tmp_path):
    store, books, res, medians = _run(tmp_path)
    clean = _build(store, books, res, medians)
    assert clean["budget_hit"] is False and clean["missing"] == []
    assert "Partial run" not in report.render_html(clean)
    res.budget_hit = True
    extra = books + [_book("three", "SUM-3")]
    rep = _build(store, extra, res, medians, part1_books=extra)
    assert rep["budget_hit"] is True and rep["missing"] == [{"lang": "tamil", "slug": "three"}]
    html = report.render_html(rep)
    assert "Partial run" in html and "three" in html
