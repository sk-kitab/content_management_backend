import json

import pytest

from source.services.translation.llm import CostMeter
from source.services.translation_v2 import engine
from source.services.translation_v2.sarvam import SarvamClient
from tests.translation_v2.fakes import FakeEmbedder, FakeLLM, FakeSarvamPost


def payload(prompt):
    return json.loads(prompt.split("INPUT:\n", 1)[1])


def responders(judge=None, refine=None):
    return {
        "entities": lambda p, s: {"entities": [{"text": "Gatorade", "type": "brand"}], "concepts": ["recovery"]},
        "glossary": lambda p, s: {"terms": {"recovery": "மீட்பு"}},
        "renders": lambda p, s: {"items": {}},
        "postedit": lambda p, s: {"paragraphs": {r["id"]: r["draft"] + " மீட்பு" for r in payload(p)["paragraphs"]
                                                 if r["editable"]}},
        "judge": judge or (lambda p, s: {"issues": []}),
        "refine": refine or (lambda p, s: {"paragraphs": {}}),
    }


@pytest.fixture
def make(tmp_path):
    def _make(judge=None, refine=None, embed=(1.0, 0.0)):
        meter = CostMeter()
        post = FakeSarvamPost()
        deps = engine.Deps(llm=FakeLLM(responders(judge, refine), meter=meter),
                           sarvam=SarvamClient(meter, api_key="k", post=post, sleep=lambda s: None),
                           embedder=FakeEmbedder(embed), meter=meter, glossary_dir=tmp_path / "g",
                           entity_dir=tmp_path / "e", work_dir=tmp_path / "w")
        return deps, post
    return _make


def run(deps, chapters, prev=None, cache=None):
    return engine.translate_book(deps, linear_id="B1", title="Good to Go", author="C A", chapters=chapters,
                                 lang="tamil", prev=prev, cache=cache or engine.WorkCache(None))


def test_fresh_run_translates_all_and_is_ready(make, chapters):
    deps, post = make()
    out = run(deps, chapters)
    assert out.status == "ready", out.reasons
    ids = [r["para_id"] for r in out.paragraphs]
    assert ids == ["c0.p0", "c0.p1", "c0.p2", "c1.p0", "c1.p1", "c1.p2", "c2.p0", "c2.p1"]
    by = {r["para_id"]: r for r in out.paragraphs}
    assert by["c0.p2"]["final_text"].startswith("Gatorade")          # entity masked, restored, kept in Latin
    assert by["c1.p2"]["final_text"] == "" and by["c2.p0"]["final_text"] == ""   # verbatim / structural
    assert out.summary_chapters["1"]["content"].endswith("\n\n---")
    assert any("⟦E0⟧" in i for i in post.inputs("ta-IN"))           # Sarvam saw the masked entity
    assert out.scores["glossary_pct"] == 100.0 and out.scores["mqm"] == 100.0
    assert out.title == "Good to Go"      # fake renders return no transliteration, so "both" falls back to the title


def test_stale_rerun_sends_only_changed_paragraph(make, chapters):
    deps, _ = make()
    first = run(deps, chapters)
    prev = {r["para_id"]: r for r in first.paragraphs}
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    deps2, post2 = make()
    second = run(deps2, chapters, prev=prev)
    assert post2.inputs("ta-IN") == ["Sleep is the only recovery tool."]
    pe = [c for c in deps2.llm.calls if c[1].startswith("postedit")]
    assert len(pe) == 1 and pe[0][1].endswith("|c1")
    assert {r["para_id"]: r["final_text"] for r in second.paragraphs}["c0.p1"] == prev["c0.p1"]["final_text"]


def test_major_issue_triggers_refine_and_rejudge_of_that_paragraph_only(make, chapters):
    calls = {"judge": []}

    def judge(p, s):
        ids = payload(p)["judge_ids"]
        calls["judge"].append(ids)
        if len(calls["judge"]) == 1 and "c0.p1" in ids:
            return {"issues": [{"para_id": "c0.p1", "category": "accuracy", "severity": "major", "quote": "q", "fix": "f"}]}
        return {"issues": []}

    deps, _ = make(judge=judge, refine=lambda p, s: {"paragraphs": {"c0.p1": "சரி 3 1 மீட்பு"}})
    out = run(deps, chapters)
    by = {r["para_id"]: r for r in out.paragraphs}
    assert by["c0.p1"]["refined"] and by["c0.p1"]["final_text"] == "சரி 3 1 மீட்பு"
    assert calls["judge"][-1] == ["c0.p1"]
    assert out.status == "ready", out.reasons


def test_low_drift_flags_needs_review_after_refine(make, chapters):
    deps, _ = make(embed=(1.0, 0.0))
    deps.embedder.embed = lambda texts: [[1.0, 0.0]] * (len(texts) // 2) + [[0.0, 1.0]] * (len(texts) // 2)
    out = run(deps, chapters)
    assert out.status == "needs_review" and any(r.startswith("drift<0.75:") for r in out.reasons)


def test_lost_mask_token_resends_unmasked(make, chapters):
    deps, post = make()
    post.transform = lambda s: s.replace("⟦E0⟧", "")          # Sarvam drops the token
    out = run(deps, chapters)
    assert "Gatorade is mostly sugar." in post.inputs("ta-IN")  # re-sent without masking
    assert out.paragraphs  # completes


def test_work_cache_resumes_without_api_calls(make, chapters, tmp_path):
    deps, post = make()
    cache = engine.WorkCache(tmp_path / "wc")
    run(deps, chapters, cache=cache)
    n_sarvam = len(post.payloads)
    deps2, post2 = make()
    run(deps2, chapters, cache=cache)
    assert len(post2.inputs("ta-IN")) == 0 and n_sarvam > 0
    cache.clear()
    assert not (tmp_path / "wc").exists()


def test_pair_cost_sums_only_that_pair():
    m = CostMeter()
    m.add("sarvam|B1|tamil", "gemini-2.5-pro", 1000, 0, 0)
    m.add("sarvam|B1|odia", "gemini-2.5-pro", 1000, 0, 0)
    m.add("entities|B1|*", "gemini-2.5-pro", 1000, 0, 0)
    assert engine.pair_cost(m, "B1", "tamil") == pytest.approx(1000 * 1.25 / 1e6)
