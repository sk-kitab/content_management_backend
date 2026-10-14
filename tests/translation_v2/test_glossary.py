import threading
import time

from source.services.translation.languages import get
from source.services.translation_v2 import glossary
from tests.translation_v2.fakes import FakeLLM


def test_load_missing_gives_defaults(tmp_path):
    g = glossary.load("tamil", tmp_path)
    assert g.rules == glossary.DEFAULT_RULES and g.terms == {} and g.overrides == {}


def test_ensure_drafts_only_missing_and_saves(tmp_path):
    llm = FakeLLM({"glossary": lambda p, s: {"terms": {"ego": "அகங்காரம்"}}})
    g = glossary.load("tamil", tmp_path)
    g.terms["mindfulness"] = {"target": "நினைவாற்றல்", "source": "human", "added": "2026-10-01"}
    glossary.save(g, tmp_path)
    g2 = glossary.ensure(llm, get("tamil"), ["mindfulness", "Ego"], tmp_path, tag="glossary|b|tamil")
    assert g2.terms["mindfulness"]["source"] == "human"
    assert g2.terms["Ego"]["target"] == "அகங்காரம்" and g2.terms["Ego"]["source"] == "auto"
    assert "ego" not in g2.terms
    assert "Ego" in llm.calls[0][2] and "mindfulness" not in llm.calls[0][2].split("INPUT:")[1]
    assert glossary.load("tamil", tmp_path).terms.keys() == g2.terms.keys()


def test_ensure_no_call_when_nothing_missing(tmp_path):
    llm = FakeLLM({})
    glossary.ensure(llm, get("tamil"), [], tmp_path, tag="glossary|b|tamil")
    assert llm.calls == []


def test_slice_for_matches_word_bounded_case_insensitive(tmp_path):
    g = glossary.Glossary("tamil", dict(glossary.DEFAULT_RULES),
                          {"ego": {"target": "அகங்காரம்"}, "habit loop": {"target": "பழக்கச் சுழற்சி"}}, {})
    assert glossary.slice_for(g, "Your Ego and the Habit Loop, not egotism") == {
        "ego": "அகங்காரம்", "habit loop": "பழக்கச் சுழற்சி"}
    assert glossary.slice_for(g, "egotism only") == {}


def test_parallel_ensure_same_language_keeps_both(tmp_path):
    def slow(concept, target):
        def respond(p, s):
            time.sleep(0.2)   # hold the window between load and save open so the threads overlap
            return {"terms": {concept: target}}
        return respond

    def run(concept, target):
        llm = FakeLLM({"glossary": slow(concept, target)})
        glossary.ensure(llm, get("tamil"), [concept], tmp_path, tag="glossary|x|tamil")

    ts = [threading.Thread(target=run, args=("ego", "அகங்காரம்")),
          threading.Thread(target=run, args=("habit", "பழக்கம்"))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert set(glossary.load("tamil", tmp_path).terms) == {"ego", "habit"}
