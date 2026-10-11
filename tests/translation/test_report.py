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
