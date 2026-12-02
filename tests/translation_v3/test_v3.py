import json

import pytest

from source.services.translation.languages import get as spec_of
from source.services.translation.llm import CostMeter, LLM
from source.services.translation_v3 import config, guard, pipeline, rulebook
from source.services.translation_v3.improve import Unit, unacceptable
from source.services.translation_v3.judge import Judge
from source.services.translation_v3.prompt import translate_system

TA = spec_of("tamil")
MR = spec_of("marathi")
RB_TA = rulebook.load("tamil", allow_draft=True)


# ── rulebooks ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lang", config.DEFAULT_LANGUAGES)
def test_every_language_has_a_loadable_draft_rulebook(lang):
    rb = rulebook.load(lang, allow_draft=True)
    assert rb.status == "draft" and rb.rules and rb.version


def test_draft_rulebook_refused_without_flag():
    with pytest.raises(rulebook.RulebookNotApproved):
        rulebook.load("tamil")


def test_prompt_contains_core_and_language_module():
    s = translate_system(TA, RB_TA)
    assert "Tamil (Tamil script)" in s and RB_TA.rules[0] in s and "exactly the same number of items" in s
    assert "ஆகையால் -> அதனால்" in s            # spec word pairs merged into the module


def test_each_language_prompt_differs():
    prompts = {l: translate_system(spec_of(l), rulebook.load(l, allow_draft=True)) for l in config.DEFAULT_LANGUAGES}
    assert len(set(prompts.values())) == 8


# ── guard ────────────────────────────────────────────────────────────────────

def test_fix_removes_double_end_and_markdown():
    assert guard.fix("தயாரா?. **முக்கியம்** என்பது") == "தயாரா? முக்கியம் என்பது"


def test_foreign_script_flagged_but_danda_in_marathi_not():
    assert guard.foreign_script_words("உள்ள সত্তை", TA) == ["সত্তை"]
    assert guard.foreign_script_words("तुम्ही कसे आहात।", MR) == []
    assert guard.foreign_script_words("ощущенияങ്ങളിൽ", spec_of("malayalam")) == ["ощущенияങ്ങളിൽ"]


def test_odia_script_name_mapping():
    assert guard.foreign_script_words("ଆପଣ କେମିତି ଅଛନ୍ତି?", spec_of("odia")) == []


def test_issues_latin_brackets_and_long_sentence():
    iss = guard.issues("இது (personalities) முக்கியம்.", TA, RB_TA)
    assert "English words in brackets" in iss
    long = " ".join(["சொல்"] * 40) + "."
    assert any("40 words" in i for i in guard.issues(long, TA, RB_TA))
    assert guard.issues("இது முக்கியம்.", TA, RB_TA) == []


# ── bar ──────────────────────────────────────────────────────────────────────

def test_unacceptable():
    ok = {"accuracy": 4, "spoken_naturalness": 4, "register_consistency": 4, "problem": ""}
    assert not unacceptable(ok)
    assert unacceptable({**ok, "spoken_naturalness": 3})
    assert unacceptable(None)


# ── end to end with fakes ────────────────────────────────────────────────────

class FakeLLM(LLM):
    """Gemini stand-in: translations come from a script; rewrites return a fixed better text."""
    def __init__(self, translations, rewrite):
        super().__init__(CostMeter())
        self.translations, self.rewrite, self.calls = translations, rewrite, []

    def gemini_json(self, prompt, system, temperature, *, tag, model="x"):
        self.calls.append((tag, model))
        if ":translate:" in tag:
            return self.translations
        return {"text": self.rewrite}


def fake_judge(good_text, bad_scores=(3, 3, 3), good_scores=(4, 4, 4)):
    def runner(system, prompt, schema):
        d = json.loads(prompt)
        if "paragraphs" in d:
            items = []
            for p in d["paragraphs"]:
                s = good_scores if p["translation"] == good_text else bad_scores
                items.append({"id": p["id"], "accuracy": s[0], "spoken_naturalness": s[1],
                              "register_consistency": s[2], "problem": "" if s == good_scores else "stiff"})
            return {"items": items}
        better_is_new = d["A"] != good_text and d["B"] == good_text or d["A"] == good_text and d["B"] != good_text
        win = "A" if d["A"] == good_text else "B"
        return {"winner": win if better_is_new else "tie", "less_accurate": "none", "reason": "natural"}
    return runner


BOOK = {"title": "T", "chapters": [{"chapter": "1", "title": "Idea",
                                    "content": "First paragraph here.\n\nSecond paragraph here."}]}


def test_pipeline_rewrites_bad_paragraph_and_gates_ready():
    good = "இது நல்ல வாக்கியம்."
    llm = FakeLLM([{"chapter": "1", "title": "கருத்து", "paragraphs": ["இது கடினமான வாக்கியம்.", good]}], good)
    r = pipeline.run(BOOK, "tamil", llm=llm, judge_runner=fake_judge(good), allow_draft=True)
    assert r["first_pass"]["unacceptable"] == 1
    assert r["final"]["unacceptable"] == 0 and r["final"]["status"] == "ready"
    assert [p["text"] for p in r["chapters"][0]["paragraphs"]] == [good, good]
    assert r["chapters"][0]["paragraphs"][0]["history"][0]["accepted"] is True
    assert all(m == config.model_for("tamil") for _, m in llm.calls)       # pinned model on every call
    assert r["rulebook"].endswith("0.1-draft") and r["rulebook_status"] == "draft"


def test_rewrite_rejected_when_not_better_goes_to_review():
    bad = "இது கடினமான வாக்கியம்."
    llm = FakeLLM([{"chapter": "1", "title": "கருத்து", "paragraphs": [bad, bad]}], "வேறு கடினமான வாக்கியம்.")
    r = pipeline.run(BOOK, "tamil", llm=llm, judge_runner=fake_judge("never"), allow_draft=True)
    assert r["final"]["status"] == "needs_review" and r["final"]["review_ids"] == ["1:0", "1:1"]
    assert len(r["rounds"]) == config.MAX_ROUNDS                        # stops after max rounds
    assert r["chapters"][0]["paragraphs"][0]["text"] == bad             # original kept


def test_paragraph_count_mismatch_raises():
    llm = FakeLLM([{"chapter": "1", "title": "x", "paragraphs": ["one only."]}], "")
    from source.services.translation_v3.translate import TranslationError
    with pytest.raises(TranslationError):
        pipeline.run(BOOK, "tamil", llm=llm, judge_runner=fake_judge("x"), allow_draft=True)


def test_guard_failure_forces_rewrite_even_with_good_scores():
    good = "இது நல்ல வாக்கியம்."
    llm = FakeLLM([{"chapter": "1", "title": "t", "paragraphs": ["இது (Meditation) வாக்கியம்.", good]}], good)
    r = pipeline.run(BOOK, "tamil", llm=llm,
                     judge_runner=fake_judge("இது (Meditation) வாக்கியம்.", good_scores=(4, 4, 4), bad_scores=(4, 4, 4)),
                     allow_draft=True)
    p0 = r["chapters"][0]["paragraphs"][0]
    assert r["first_pass"]["guard_failures"] == 1 and p0["history"]


def test_pairwise_requires_both_orders():
    calls = []

    def runner(system, prompt, schema):
        calls.append(json.loads(prompt))
        return {"winner": "tie", "less_accurate": "none", "reason": "same"}
    ok, _ = Judge(TA, RB_TA, runner).rewrite_is_better("e", "old", "new")
    assert not ok and len(calls) == 2 and calls[0]["B"] == "new" and calls[1]["A"] == "new"


def test_markdown_kept_when_english_has_it_stripped_when_not():
    assert guard.fix("*ஆன்மீகம்* நூல்", english="the *Spiritual Anatomy* book") == "*ஆன்மீகம்* நூல்"
    assert guard.fix("*ஆன்மீகம்* நூல்", english="the book") == "ஆன்மீகம் நூல்"
    assert not any("markdown" in i for i in guard.issues("*ஆன்மீகம்* நூல்.", TA, RB_TA, english="*X* y"))
    assert any("markdown" in i for i in guard.issues("*ஆன்மீகம்* நூல்.", TA, RB_TA, english="x y"))


def test_existing_translation_is_kept_as_draft_and_improved_without_translating():
    good = "இது நல்ல வாக்கியம்."
    llm = FakeLLM([], good)
    existing = [{"chapter": "1", "title": "கருத்து", "content": "இது கடினமான வாக்கியம்.\n\n" + good}]
    r = pipeline.run(BOOK, "tamil", llm=llm, judge_runner=fake_judge(good), allow_draft=True, existing=existing)
    assert not any(":translate:" in t for t, _ in llm.calls)           # no Gemini translate call
    assert r["chapters"][0]["source"] == "existing"
    assert r["chapters"][0]["paragraphs"][0]["draft"] == "இது கடினமான வாக்கியம்."
    assert r["final"]["status"] == "ready"


def test_existing_with_wrong_paragraph_count_falls_back_to_fresh_translation():
    good = "இது நல்ல வாக்கியம்."
    llm = FakeLLM([{"chapter": "1", "title": "t", "paragraphs": [good, good]}], good)
    r = pipeline.run(BOOK, "tamil", llm=llm, judge_runner=fake_judge(good), allow_draft=True,
                     existing=[{"chapter": "1", "title": "x", "content": "only one paragraph"}])
    assert r["chapters"][0]["source"] == "translated"


def test_judge_failure_is_counted_and_unscored_run_is_not_a_quality_result():
    good = "இது நல்ல வாக்கியம்."
    llm = FakeLLM([{"chapter": "1", "title": "t", "paragraphs": [good, good]}], good)

    def down(system, prompt, schema):
        raise RuntimeError("claude exit 1: usage limit")
    r = pipeline.run(BOOK, "tamil", llm=llm, judge_runner=down, allow_draft=True)
    assert r["final"]["status"] == "judge_incomplete" and r["judge_failures"] > 0


def test_claude_runner_retries_then_succeeds(monkeypatch):
    import subprocess
    from source.services.translation_v3 import judge as j
    calls = []

    def fake_run(cmd, **kw):
        calls.append(1)
        out = ('{"is_error": true, "result": "rate limited"}' if len(calls) < 3
               else '{"structured_output": {"items": []}}')
        return subprocess.CompletedProcess(cmd, 1 if len(calls) < 3 else 0, out, "")
    monkeypatch.setattr(j.subprocess, "run", fake_run)
    waits = []
    assert j.claude_runner(sleep=waits.append)("s", "p", {}) == {"items": []}
    assert len(calls) == 3 and waits == [20, 60]


def test_gemini_runner_returns_json_and_turns_llm_errors_into_judge_failures():
    from source.services.translation.llm import LLMError
    from source.services.translation_v3.judge import gemini_runner

    class L:
        def __init__(self, out): self.out, self.seen = out, None
        def gemini_json(self, prompt, system, temp, *, tag, model):
            self.seen = (model, temp)
            if isinstance(self.out, Exception):
                raise self.out
            return self.out

    ok = L({"items": []})
    assert gemini_runner(ok, "gemini-4-argon")("sys", "p", {"type": "object"}) == {"items": []}
    assert ok.seen == ("gemini-4-argon", 0.0)
    with pytest.raises(RuntimeError):
        gemini_runner(L(LLMError("boom")), "m")("s", "p", {})
    with pytest.raises(ValueError):
        gemini_runner(L(["x"]), "m")("s", "p", {})
