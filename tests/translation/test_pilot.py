import json

import pytest

from source.services.translation import judge, pilot
from source.services.translation.languages import get
from source.services.translation.llm import CostMeter
from source.services.translation.sources import Book
from tests.translation.fakes import FakeLLM

TA = get("tamil")
P = "நீங்கள் ஒவ்வொரு நாளும் சிறிய பழக்கங்களை மாற்றலாம். இது உங்கள் வாழ்க்கையை மாற்றும்."


def _book(slug="atomic-habits", linear_id="SUM-1"):
    chapters = [{"chapter": "1", "title": "What you'll learn", "content": "a b c\n\nd e f"},
                {"chapter": "2", "title": "Key Idea 1 of 1: Start small", "content": "g h i\n\nj k l"},
                {"chapter": "3", "title": "Final Summary", "content": "m n o\n\np q r"}]
    return Book(linear_id, slug.replace("-", " ").title(), "Author", slug, 100, 4.5, "books/x.pdf", chapters)


def _translate(prompt, system):
    src = json.loads(prompt.split("\n", 1)[1])
    heads = {"1": TA.learn_heading, "2": TA.format_key_idea(1, 1), "3": TA.final_heading}
    return [{"chapter": c["chapter"], "title": heads[c["chapter"]], "content": f"{P}\n\n{P}"} for c in src]


SUMMARY = f"{TA.format_key_idea(1, 1)}\n{P}\n\n{TA.final_heading}\n{P}"


def _scores(metrics):
    return {"scores": {m: {"score": 4, "reason": "ok"} for m in metrics}, "issues": []}


def _judge(prompt, system):
    if "Output 1" in prompt:
        return {"metrics": {m: {"winner": "tie", "reason": ""} for m in judge.CMP_METRICS}}
    if "covers it" in system:
        return {"items": [{"index": 1, "status": "covered", "note": ""}]}
    if "no reference" in prompt:
        return _scores(judge.FREE_METRICS)
    return _scores(judge.SCORE_METRICS)


def _llm(meter=None, fail_slug=None):
    def translate(prompt, system):
        if fail_slug and fail_slug in prompt:
            raise RuntimeError("model exploded")
        return _translate(prompt, system)
    return FakeLLM({"A:translate": translate, "A:review": lambda p, s: {"rewrites": []},
                    "B:book": lambda p, s: P, "B:summarise": lambda p, s: SUMMARY,
                    "C:summarise": lambda p, s: SUMMARY, "judge:": _judge}, meter=meter)


def test_route_a_writes_outputs_and_resumes_without_calls(tmp_path):
    store, llm, book = pilot.Store(tmp_path), _llm(), _book()
    pilot.run_route_a(llm, store, book, TA)
    for name in ("A.json", "A.md", "A.review.json", "A.checks.json", "A.scores.json"):
        assert store.has("tamil", book.slug, name), name
    assert store.read("tamil", book.slug, "A.scores.json")["mean"]["accuracy"] == 4
    n = len(llm.calls)
    pilot.run_route_a(llm, store, book, TA)
    assert len(llm.calls) == n


def test_store_write_is_atomic(tmp_path, monkeypatch):
    store = pilot.Store(tmp_path)

    def boom(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(pilot.os, "replace", boom)
    with pytest.raises(OSError):
        store.write("tamil", "b", "A.json", {"x": 1})
    assert not store.has("tamil", "b", "A.json")


def test_full_pilot_runs_all_routes_and_compare(tmp_path):
    store, llm = pilot.Store(tmp_path), _llm()
    books = [_book("one", "SUM-1"), _book("two", "SUM-2")]
    res = pilot.run_pilot(llm, store, books, [TA], compare_n=1, routes={"A", "B", "C"},
                          book_text_fn=lambda b: "english book text " * 50, workers=1)
    assert res.failures == [] and not res.budget_hit
    assert res.compare_books == ["one"]
    cmp = store.read("tamil", "one", "compare.json")
    assert set(cmp) == {"A-B", "A-C", "B-C"}
    for r in "ABC":
        assert store.has("tamil", "one", f"{r}.free.json") and store.has("tamil", "one", f"{r}.coverage.json")
    assert store.has("tamil", "one", "A.length.json")
    assert not store.has("tamil", "two", "B.json")


def test_every_cost_tag_carries_the_book_slug(tmp_path):
    llm = _llm()
    books = [_book("one", "SUM-1"), _book("two", "SUM-2")]
    pilot.run_pilot(llm, pilot.Store(tmp_path), books, [TA], compare_n=1, routes={"A", "B", "C"},
                    book_text_fn=lambda b: "english book text " * 50, workers=1)
    tags = set(llm.meter.by_tag)
    assert all(len(t.split(":")) == 4 and t.split(":")[2] == "tamil" and t.split(":")[3] in ("one", "two")
               for t in tags), tags
    for want in ("A:translate:tamil:one", "A:review:tamil:one", "B:book:tamil:one", "B:summarise:tamil:one",
                 "C:summarise:tamil:one", "judge:A:tamil:one", "judge:B:tamil:one", "judge:cmp:tamil:one"):
        assert want in tags, want
    assert any(t.startswith("judge:rerun:tamil:") for t in tags)


def test_one_failing_book_does_not_stop_others(tmp_path):
    store, llm = pilot.Store(tmp_path), _llm(fail_slug="Two")
    books = [_book("one", "SUM-1"), _book("two", "SUM-2")]
    books[1].chapters[0]["title"] = "What you'll learn Two"
    res = pilot.run_pilot(llm, store, books, [TA], compare_n=0, routes={"A"},
                          book_text_fn=lambda b: "", workers=1)
    assert store.has("tamil", "one", "A.scores.json")
    assert [f["slug"] for f in res.failures] == ["two"]
    assert "model exploded" in res.failures[0]["error"]


def test_missing_pdf_swaps_in_next_book(tmp_path):
    store, llm = pilot.Store(tmp_path), _llm()
    books = [_book("one", "SUM-1"), _book("two", "SUM-2"), _book("three", "SUM-3")]

    def text(b):
        if b.slug == "one":
            raise FileNotFoundError("no pdf")
        return "english book text " * 50
    res = pilot.run_pilot(llm, store, books, [TA], compare_n=1, routes={"A", "C"},
                          book_text_fn=text, workers=1, part1_n=2)
    assert res.compare_books == ["two"]
    assert res.swaps == [{"skipped": "one", "reason": "no pdf"}]


def test_budget_cap_stops_and_flags(tmp_path):
    meter = CostMeter(max_usd=0.02)          # FakeLLM bills ~$0.011 per call
    store, llm = pilot.Store(tmp_path), _llm(meter=meter)
    res = pilot.run_pilot(llm, store, [_book()], [TA], compare_n=0, routes={"A"},
                          book_text_fn=lambda b: "", workers=1)
    assert res.budget_hit


def test_estimate_route_b_costs_more_than_c():
    est = pilot.estimate_usd([_book()], [TA], compare_n=1, routes={"A", "B", "C"}, book_words={"SUM-1": 80_000})
    assert est["B"] > est["C"] > 0 and est["A"] > 0


def test_failed_route_a_is_not_retried_in_part_2(tmp_path):
    store, llm = pilot.Store(tmp_path), _llm(fail_slug="Two")
    book = _book("two", "SUM-2")
    book.chapters[0]["title"] = "What you'll learn Two"
    res = pilot.run_pilot(llm, store, [book], [TA], compare_n=1, routes={"A"},
                          book_text_fn=lambda b: "", workers=1)
    assert [f["step"] for f in res.failures].count("A") == 1
    assert res.compare_books == ["two"]
    translate_calls = [t for _, t, _ in llm.calls if t.startswith("A:translate")]
    assert len(translate_calls) == 1


def test_budget_hit_in_part_1_skips_pdf_fetch(tmp_path):
    store = pilot.Store(tmp_path)
    llm = _llm(meter=CostMeter(max_usd=0.02))      # cap is hit during Part 1 route A
    fetched = []

    def text(b):
        fetched.append(b.slug)
        return "english book text " * 50
    res = pilot.run_pilot(llm, store, [_book("one", "SUM-1")], [TA], compare_n=1, routes={"A", "B", "C"},
                          book_text_fn=text, workers=1)
    assert res.budget_hit
    assert fetched == []
    assert res.compare_books == []
    assert res.swaps == []
