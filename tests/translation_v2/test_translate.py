import json

import pytest

from source.services.translation.languages import get
from source.services.translation.llm import LLMError
from source.services.translation_v2 import translate
from tests.translation_v2.fakes import FakeLLM

TAG = "translate|b|tamil|c1"
ROWS = [{"id": "c1.p0", "english": "Title", "editable": False, "current": "தலைப்பு"},
        {"id": "c1.p1", "english": "Body one.", "editable": True, "current": None},
        {"id": "c1.p2", "english": "Body two.", "editable": True, "current": None}]


def payload(prompt):
    return json.loads(prompt.split("INPUT:\n", 1)[1])


def editable_ids(prompt):
    return [r["id"] for r in payload(prompt)["paragraphs"] if r["editable"]]


def echo(p, s):
    return {"paragraphs": {i: f"மொழி {i}" for i in editable_ids(p)}}


def test_translates_editable_paragraphs_only():
    llm = FakeLLM({"translate": echo})
    out = translate.translate_chapter(llm, get("tamil"), ROWS, {"body": "உடல்"}, {"X": "X"}, tag=TAG)
    assert out == {"c1.p1": "மொழி c1.p1", "c1.p2": "மொழி c1.p2"}
    p = payload(llm.calls[0][2])
    assert p["glossary"] == {"body": "உடல்"} and p["entities"] == {"X": "X"}
    assert p["paragraphs"][0] == ROWS[0]                  # context row sent with its current text
    assert len(llm.calls) == 1


def test_system_prompt_has_register_rule():
    seen = {}

    def responder(p, s):
        seen["system"] = s
        return echo(p, s)

    translate.translate_chapter(FakeLLM({"translate": responder}), get("tamil"), ROWS, {}, {}, tag=TAG)
    assert "simple, warm, spoken" in seen["system"] and "Tamil" in seen["system"]
    assert "This replaces the Input/Output format above" in seen["system"]


def test_returned_context_id_is_a_mismatch_and_dropped_by_retry():
    answers = [{"paragraphs": {"c1.p0": "x", "c1.p1": "a", "c1.p2": "b"}}, {"paragraphs": {"c1.p1": "a", "c1.p2": "b"}}]
    llm = FakeLLM({"translate": lambda p, s: answers.pop(0)})
    assert translate.translate_chapter(llm, get("tamil"), ROWS, {}, {}, tag=TAG) == {"c1.p1": "a", "c1.p2": "b"}
    assert len(llm.calls) == 2


def test_mismatch_retries_then_splits_in_half():
    def responder(p, s):
        ids = editable_ids(p)
        if len(ids) > 1:
            return {"paragraphs": {ids[0]: "only one"}}          # drops a paragraph when asked for two
        return {"paragraphs": {ids[0]: f"மொழி {ids[0]}"}}

    llm = FakeLLM({"translate": responder})
    out = translate.translate_chapter(llm, get("tamil"), ROWS, {}, {}, tag=TAG)
    assert out == {"c1.p1": "மொழி c1.p1", "c1.p2": "மொழி c1.p2"}
    asked = [editable_ids(c[2]) for c in llm.calls]
    assert asked == [["c1.p1", "c1.p2"], ["c1.p1", "c1.p2"], ["c1.p1"], ["c1.p2"]]
    assert all(payload(c[2])["paragraphs"][0] == ROWS[0] for c in llm.calls)   # context kept in every half
    second_half = {r["id"]: r for r in payload(llm.calls[3][2])["paragraphs"]}
    assert second_half["c1.p1"] == {**ROWS[1], "editable": False, "current": "மொழி c1.p1"}   # fresh first half
    first_half = {r["id"]: r for r in payload(llm.calls[2][2])["paragraphs"]}
    assert first_half["c1.p2"] == {**ROWS[2], "editable": False}                       # other half as context


def test_empty_text_and_llm_error_count_as_failures():
    answers = [LLMError("bad json"), {"paragraphs": {"c1.p1": "a", "c1.p2": "  "}}]

    def responder(p, s):
        a = answers.pop(0) if answers else echo(p, s)
        if isinstance(a, Exception):
            raise a
        return a

    llm = FakeLLM({"translate": responder})
    out = translate.translate_chapter(llm, get("tamil"), ROWS, {}, {}, tag=TAG)
    assert set(out) == {"c1.p1", "c1.p2"} and len(llm.calls) == 4


def test_split_failure_raises():
    def responder(p, s):
        ids = editable_ids(p)
        if ids == ["c1.p2"]:
            return {"paragraphs": {}}
        return {"paragraphs": {ids[0]: "x"}}

    llm = FakeLLM({"translate": responder})
    with pytest.raises(translate.TranslationError, match="c1.p2"):
        translate.translate_chapter(llm, get("tamil"), ROWS, {}, {}, tag=TAG)
    assert len(llm.calls) == 4


def test_no_editable_rows_makes_no_call():
    llm = FakeLLM({})
    assert translate.translate_chapter(llm, get("tamil"), ROWS[:1], {}, {}, tag=TAG) == {}
    assert llm.calls == []


def test_truncation_skips_full_retry_and_splits():
    def responder(p, s):
        ids = editable_ids(p)
        if len(ids) > 1:
            raise LLMError("output truncated (MAX_TOKENS)")
        return {"paragraphs": {ids[0]: "x"}}

    llm = FakeLLM({"translate": responder})
    assert translate.translate_chapter(llm, get("tamil"), ROWS, {}, {}, tag=TAG) == {"c1.p1": "x", "c1.p2": "x"}
    assert [editable_ids(c[2]) for c in llm.calls] == [["c1.p1", "c1.p2"], ["c1.p1"], ["c1.p2"]]


def test_single_editable_paragraph_split_tries_it_once_more():
    llm = FakeLLM({"translate": lambda p, s: {"paragraphs": {}}})
    with pytest.raises(translate.TranslationError, match="c1.p1"):
        translate.translate_chapter(llm, get("tamil"), ROWS[:2], {}, {}, tag=TAG)
    assert [editable_ids(c[2]) for c in llm.calls] == [["c1.p1"]] * 3


def test_odd_count_splits_one_then_two():
    rows = ROWS + [{"id": "c1.p3", "english": "Body three.", "editable": True, "current": None}]

    def responder(p, s):
        ids = editable_ids(p)
        return {"paragraphs": {i: f"மொழி {i}" for i in ids[:2]}}       # drops anything past two

    llm = FakeLLM({"translate": responder})
    out = translate.translate_chapter(llm, get("tamil"), rows, {}, {}, tag=TAG)
    assert out == {i: f"மொழி {i}" for i in ("c1.p1", "c1.p2", "c1.p3")}
    assert [editable_ids(c[2]) for c in llm.calls][2:] == [["c1.p1"], ["c1.p2", "c1.p3"]]
