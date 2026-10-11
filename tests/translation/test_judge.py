# backend/tests/translation/test_judge.py
import random

import pytest

from source.services.translation import judge
from source.services.translation.languages import get
from tests.translation.fakes import FakeLLM

TA = get("tamil")


def _scores(metrics, value=4):
    return {"scores": {m: {"score": value, "reason": "ok"} for m in metrics},
            "issues": [{"quote": "q", "problem": "p", "suggested_fix": "f", "metric": metrics[0]}]}


def test_score_book_weights_by_english_length_and_tracks_min():
    english = [{"chapter": "1", "title": "", "content": "x" * 300},
               {"chapter": "2", "title": "", "content": "x" * 100}]
    translated = [{"chapter": "1", "title": "", "content": "த"}, {"chapter": "2", "title": "", "content": "த"}]
    answers = iter([_scores(judge.SCORE_METRICS, 5), _scores(judge.SCORE_METRICS, 1)])
    llm = FakeLLM({"judge:": lambda p, s: next(answers)})
    out = judge.score_book(llm, english, translated, TA, tag="judge:A:tamil")
    assert out["mean"]["accuracy"] == pytest.approx(4.0)   # (5*300 + 1*100) / 400
    assert out["min"]["accuracy"] == 1
    assert out["issues"][0]["chapter"] == "1"


def test_out_of_range_score_raises():
    llm = FakeLLM({"judge:": lambda p, s: _scores(judge.SCORE_METRICS, 7)})
    with pytest.raises(judge.JudgeError):
        judge.score(llm, {"title": "", "content": "e"}, {"title": "", "content": "t"}, TA, tag="judge:A:tamil")


def test_non_integer_score_raises():
    bad = _scores(judge.SCORE_METRICS)
    bad["scores"]["fluency"]["score"] = "4"
    llm = FakeLLM({"judge:": lambda p, s: bad})
    with pytest.raises(judge.JudgeError):
        judge.score(llm, {"title": "", "content": "e"}, {"title": "", "content": "t"}, TA, tag="judge:A:tamil")


def test_score_free_only_reference_free_metrics():
    llm = FakeLLM({"judge:": lambda p, s: _scores(judge.FREE_METRICS)})
    out = judge.score_free(llm, "உரை", TA, tag="judge:free:tamil")
    assert set(out["scores"]) == set(judge.FREE_METRICS)
    assert "English" not in llm.calls[0][2]


def test_score_free_system_is_not_framed_as_translation():
    systems = []
    llm = FakeLLM({"judge:free": lambda p, s: systems.append(s) or _scores(judge.FREE_METRICS),
                   "judge:A": lambda p, s: systems.append(s) or _scores(judge.SCORE_METRICS)})
    judge.score_free(llm, "உரை", TA, tag="judge:free:tamil")
    judge.score(llm, {"title": "", "content": "e"}, {"title": "", "content": "t"}, TA, tag="judge:A:tamil")
    free, scored = systems
    assert "translation" not in free.lower() and "summaries" in free and "native Tamil listeners" in free
    assert "translations of English book summaries" in scored
    for m in judge.FREE_METRICS:
        assert judge.RUBRIC[m] in free


@pytest.mark.parametrize("seed", range(6))
def test_compare_runs_both_orders_and_maps_winner_back(seed):
    def answer(prompt, system):
        first_is_x = prompt.index("XTEXT") < prompt.index("YTEXT")
        winner = "1" if first_is_x else "2"     # judge always prefers the X text
        return {"metrics": {m: {"winner": winner, "reason": "r"} for m in judge.CMP_METRICS}}

    llm = FakeLLM({"judge:": answer})
    out = judge.compare(llm, [{"title": "KI", "content": "c"}], "XTEXT", "YTEXT", TA,
                        rng=random.Random(seed), labels=("A", "B"), tag="judge:cmp:tamil")
    assert all(w == "A" for w in out["winners"].values())
    assert all(out["orders_agree"].values())
    assert len(llm.calls) == 2
    firsts = {p.index("XTEXT") < p.index("YTEXT") for _, _, p in llm.calls}
    assert firsts == {True, False}


def test_compare_position_biased_judge_yields_ties():
    llm = FakeLLM({"judge:": lambda p, s: {"metrics": {m: {"winner": "1", "reason": "r"}
                                                       for m in judge.CMP_METRICS}}})
    out = judge.compare(llm, [], "a", "b", TA, rng=random.Random(1), labels=("A", "B"), tag="judge:cmp:tamil")
    assert set(out["winners"].values()) == {"tie"}
    assert not any(out["orders_agree"].values())


def test_compare_tie_passes_through():
    llm = FakeLLM({"judge:": lambda p, s: {"metrics": {m: {"winner": "tie", "reason": ""} for m in judge.CMP_METRICS}}})
    out = judge.compare(llm, [], "a", "b", TA, rng=random.Random(1), labels=("A", "C"), tag="judge:cmp:tamil")
    assert set(out["winners"].values()) == {"tie"}
    assert all(out["orders_agree"].values())


def test_coverage_counts_partial_as_half_and_missing_indices_as_missing():
    llm = FakeLLM({"judge:": lambda p, s: {"items": [
        {"index": 1, "status": "covered", "note": ""}, {"index": 2, "status": "partial", "note": ""}]}})
    ideas = [{"title": f"K{i}", "content": "c"} for i in range(4)]
    out = judge.key_idea_coverage(llm, ideas, "உரை", TA, tag="judge:cov:tamil")
    assert out["coverage"] == pytest.approx(1.5 / 4)


def test_ship_ready_gate():
    good = {"mean": {"accuracy": 4.2, "completeness": 4.0, "sense_idioms": 4.1, "fluency": 3.5,
                     "register": 3.0, "terminology": 3.2},
            "min": {"accuracy": 3, "sense_idioms": 3, "completeness": 3, "fluency": 3, "register": 3, "terminology": 3}}
    assert judge.ship_ready(True, good)
    assert not judge.ship_ready(False, good)
    low_chapter = {**good, "min": {**good["min"], "sense_idioms": 2}}
    assert not judge.ship_ready(True, low_chapter)
    low_mean = {**good, "mean": {**good["mean"], "completeness": 3.9}}
    assert not judge.ship_ready(True, low_mean)
