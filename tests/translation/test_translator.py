import json

import pytest

from source.services.translation import prompts, translator
from source.services.translation.languages import get
from tests.translation.fakes import FakeLLM

TA = get("tamil")


def _chapters(n, words=10):
    return [{"chapter": str(i), "title": f"T{i}", "content": " ".join(["w"] * words)} for i in range(1, n + 1)]


def _echo_translate(prompt, system):
    src = json.loads(prompt.split("\n", 1)[1])
    return [{"chapter": c["chapter"], "title": "த" + c["title"], "content": "த" + c["content"]} for c in src]


def test_prompts_carry_language_settings():
    s = prompts.translation_system(TA)
    assert "Tamil" in s and TA.final_heading in s and TA.format_key_idea("X", "Y") in s
    assert "Translate meaning, not words" in s
    assert TA.script_example_wrong in s
    assert TA.final_heading in prompts.output_language_instruction(TA)
    assert "Tamil" in prompts.review_system(TA)


def test_chunking_keeps_order_and_word_cap():
    chunks = translator.chunk_chapters(_chapters(5, words=2500), max_words=6000)
    assert [[c["chapter"] for c in ch] for ch in chunks] == [["1", "2"], ["3", "4"], ["5"]]


def test_translate_chapters_merges_chunks_in_order():
    llm = FakeLLM({"A:translate": _echo_translate})
    out = translator.translate_chapters(llm, _chapters(5, words=2500), TA, tag="A:translate:tamil")
    assert [c["chapter"] for c in out] == ["1", "2", "3", "4", "5"]
    assert out[0]["title"] == "தT1"
    assert len(llm.calls) == 3


def test_wrong_chapter_numbers_retry_once_then_raise():
    llm = FakeLLM({"A:translate": lambda p, s: [{"chapter": "9", "title": "x", "content": "y"}]})
    with pytest.raises(translator.TranslationError):
        translator.translate_chapters(llm, _chapters(1), TA, tag="A:translate:tamil")
    assert len(llm.calls) == 2


def test_review_applies_matches_and_logs_unapplied():
    tr = [{"chapter": "1", "title": "தலைப்பு", "content": "பழைய வாக்கியம். மற்றது."}]
    rewrites = {"rewrites": [
        {"original_text": "பழைய வாக்கியம்", "rewritten_text": "புதிய வாக்கியம்", "reason": "r"},
        {"original_text": "இல்லாத உரை", "rewritten_text": "x", "reason": "r"},
    ]}
    llm = FakeLLM({"A:review": lambda p, s: rewrites})
    out, log = translator.review(llm, _chapters(1), tr, TA, tag="A:review:tamil")
    assert out[0]["content"].startswith("புதிய வாக்கியம்")
    assert tr[0]["content"].startswith("பழைய")   # input not mutated
    assert len(log.applied) == 1 and log.unapplied[0]["original_text"] == "இல்லாத உரை"


def test_review_prompt_contains_full_english():
    english = [{"chapter": "1", "title": "T", "content": "e" * 5000}]
    llm = FakeLLM({"A:review": lambda p, s: {"rewrites": []}})
    translator.review(llm, english, [{"chapter": "1", "title": "த", "content": "த"}], TA, tag="A:review:tamil")
    assert "e" * 5000 in llm.calls[0][2]


def test_chunk_text_splits_on_paragraphs_and_long_paragraphs():
    text = "\n\n".join(" ".join(["w"] * 3000) for _ in range(3)) + "\n\n" + " ".join(["z"] * 9000)
    chunks = translator.chunk_text(text, max_words=8000)
    assert all(len(c.split()) <= 8000 for c in chunks)
    assert sum(len(c.split()) for c in chunks) == 18000


def test_translate_book_text_joins_chunks():
    llm = FakeLLM({"B:book": lambda p, s: "தமிழ் பகுதி"})
    out = translator.translate_book_text(llm, " ".join(["w"] * 9000), TA, tag="B:book:tamil")
    assert out == "தமிழ் பகுதி\n\nதமிழ் பகுதி"
