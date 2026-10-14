from source.services.translation.checks import CheckResult
from source.services.translation.languages import get
from source.services.translation.llm import CostMeter, LLMError
from source.services.translation_v2 import qa
from source.services.translation_v2.sarvam import SarvamClient
from tests.translation_v2.fakes import FakeEmbedder, FakeLLM, FakeSarvamPost


def test_drift_back_translates_to_english():
    post = FakeSarvamPost()
    sc = SarvamClient(CostMeter(), api_key="k", post=post, sleep=lambda s: None)
    out = qa.drift(sc, FakeEmbedder(), "tamil", {"c1.p1": ("Sleep well.", "நன்றாக தூங்கு.")}, tag="drift|b|tamil")
    assert out == {"c1.p1": {"back_translation": "back translated text", "drift": 1.0}}
    assert post.payloads[0]["source_language_code"] == "ta-IN" and post.payloads[0]["target_language_code"] == "en-IN"


def test_judge_filters_bad_issues():
    rows = [{"id": "c1.p1", "english": "e", "translation": "t"}, {"id": "c1.p2", "english": "e2", "translation": "t2"}]
    llm = FakeLLM({"judge": lambda p, s: {"issues": [
        {"para_id": "c1.p1", "category": "accuracy", "severity": "major", "quote": "t", "fix": "x"},
        {"para_id": "c9.p9", "category": "accuracy", "severity": "major", "quote": "t", "fix": "x"},
        {"para_id": "c1.p1", "category": "vibes", "severity": "major", "quote": "t", "fix": "x"},
        {"para_id": "c1.p2", "category": "fluency", "severity": "catastrophic", "quote": "t", "fix": "x"},
        {"para_id": "c1.p2", "category": "fluency", "severity": "minor", "quote": "t", "fix": "x"}]}})
    issues = qa.judge_chapter(llm, get("tamil"), rows, ["c1.p1", "c1.p2"], tag="judge|b|tamil|c1")
    assert [(i["para_id"], i["severity"]) for i in issues] == [("c1.p1", "major"), ("c1.p2", "minor")]


def test_judge_retries_once_then_unjudged():
    n = {"calls": 0}

    def boom(p, s):
        n["calls"] += 1
        raise LLMError("bad json")

    llm = FakeLLM({"judge": boom})
    assert qa.judge_chapter(llm, get("tamil"), [{"id": "c1.p1", "english": "e", "translation": "t"}],
                            ["c1.p1"], tag="judge|b|tamil|c1") is None
    assert n["calls"] == 2


def test_mqm_score():
    issues = [{"severity": "minor"}, {"severity": "major"}, {"severity": "critical"}]
    score, counts = qa.mqm_score(issues, 1000)
    assert score == 69.0 and counts == {"minor": 1, "major": 1, "critical": 1}
    assert qa.mqm_score([{"severity": "critical"}] * 10, 100)[0] == 0.0


def _ok_checks():
    return [CheckResult("script_purity", True, 1, 0.97)]


def test_gate_ready():
    status, reasons = qa.gate("tamil", _ok_checks(), 96.0, 92.0, {"critical": 0}, {"c1.p1": 0.9}, [], [])
    assert (status, reasons) == ("ready", [])


def test_gate_boundaries_and_reasons():
    bad_check = [CheckResult("leftover_english", False, 2, 0), CheckResult("punctuation", False, 0.3, 0.2, hard=False)]
    status, reasons = qa.gate("tamil", bad_check, 94.9, 89.9, {"critical": 1},
                              {"c1.p1": 0.74, "c1.p2": None}, ["c3"], ["postedit_fallback:c2"])
    assert status == "needs_review"
    assert reasons == ["check:leftover_english", "glossary<95:94.9", "critical:1", "mqm<90:89.9",
                       "drift<0.75:c1.p1", "unjudged:c3", "postedit_fallback:c2"]


def test_gate_odia_stricter():
    assert qa.gate("odia", _ok_checks(), 100, 92.0, {"critical": 0}, {}, [], [])[0] == "needs_review"
    assert qa.gate("odia", _ok_checks(), 100, 93.0, {"critical": 0}, {}, [], [])[0] == "ready"
