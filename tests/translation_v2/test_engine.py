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


def test_unchanged_paragraph_failure_still_gates_partial_rerun(make, chapters):
    import re
    deps, _ = make()
    base = deps.llm.responders["postedit"]

    def bad(p, s):
        out = base(p, s)
        if "c0.p1" in out["paragraphs"]:
            out["paragraphs"]["c0.p1"] = re.sub(r"\d", "", out["paragraphs"]["c0.p1"])
        return out

    deps.llm.responders["postedit"] = bad
    first = run(deps, chapters)
    by = {r["para_id"]: r for r in first.paragraphs}
    assert any(r.startswith("para:c0.p1:numbers") for r in first.reasons), first.reasons
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    deps2, _ = make()
    second = run(deps2, chapters, prev=by)
    assert second.status == "needs_review"
    assert any(r.startswith("para:c0.p1:numbers") for r in second.reasons), second.reasons


def test_failed_judge_not_cached(make, chapters, tmp_path):
    from source.services.translation.llm import LLMError

    def boom(p, s):
        raise LLMError("x")

    deps, _ = make(judge=boom)
    cache = engine.WorkCache(tmp_path / "wc")
    out = run(deps, chapters, cache=cache)
    assert any(r.startswith("unjudged:") for r in out.reasons) or out.scores["unjudged"]
    deps2, _ = make()
    out2 = run(deps2, chapters, cache=cache)
    assert [c for c in deps2.llm.calls if c[1].startswith("judge")]
    assert out2.scores["unjudged"] == [] and not any(r.startswith("unjudged:") for r in out2.reasons)


def test_corrupt_cache_file_is_a_miss(make, chapters, tmp_path):
    (tmp_path / "wc").mkdir()
    (tmp_path / "wc" / "sarvam.json").write_text("{trunc", encoding="utf-8")
    deps, post = make()
    out = run(deps, chapters, cache=engine.WorkCache(tmp_path / "wc"))
    assert out.paragraphs and post.inputs("ta-IN")
    assert not list((tmp_path / "wc").glob("*.tmp"))


def test_partial_rerun_judges_only_working_ids(make, chapters):
    deps, _ = make()
    first = run(deps, chapters)
    prev = {r["para_id"]: r for r in first.paragraphs}
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    seen = []

    def judge(p, s):
        seen.append(payload(p)["judge_ids"])
        return {"issues": []}

    deps2, _ = make(judge=judge)
    run(deps2, chapters, prev=prev)
    assert seen[0] == ["c1.p1"]


def test_unjudged_carries_forward_and_is_rejudged(make, chapters):
    from source.services.translation.llm import LLMError

    def boom(p, s):
        raise LLMError("x")

    deps, _ = make(judge=boom)
    first = run(deps, chapters)
    assert first.scores["unjudged"] == sorted(set(first.scores["unjudged"]))
    by = {r["para_id"]: r for r in first.paragraphs}
    assert by["c0.p1"]["issues"] is None
    prev = {k: dict(v, issues=([] if k != "c0.p1" else None)) for k, v in by.items()}
    seen = []

    def judge(p, s):
        seen.append(payload(p)["judge_ids"])
        return {"issues": []}

    deps2, post2 = make(judge=judge)
    out = run(deps2, chapters, prev=prev)
    assert post2.inputs("ta-IN") == [] and seen == [["c0.p1"]]
    assert out.scores["unjudged"] == []


def test_build_deps_requires_anthropic_key(monkeypatch):
    monkeypatch.setattr(engine, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        engine.build_deps()


def test_scores_record_judge_model_renders_and_glossary(make, chapters):
    deps, _ = make()
    out = run(deps, chapters)
    assert out.scores["judge_model"] == "fake-judge"
    assert out.scores["renders"]["Gatorade"] == "Gatorade"
    assert out.scores["glossary_slice"] == {"recovery": "மீட்பு"}


def test_partial_rerun_keeps_base_renders_for_existing_entities(make, chapters):
    def ents(p, s):
        text = p.split("INPUT:\n", 1)[1]
        return {"entities": [{"text": n, "type": "person"} for n in ("Aschwanden", "Noakes") if n in text],
                "concepts": ["recovery"]}

    def renders_v(names):
        return lambda p, s: {"items": {n: {"translit": r, "native": ""} for n, r in names.items()}}

    chapters["0"]["content"] = "Recovery takes 3 days, not 1.\n\nGatorade is mostly sugar, says Aschwanden."
    deps, _ = make()
    deps.llm.responders["entities"] = ents
    deps.llm.responders["renders"] = renders_v({"Aschwanden": "ஆஷ்வாண்டன்"})
    first = run(deps, chapters)
    assert first.scores["renders"]["Aschwanden"] == "ஆஷ்வாண்டன்"
    prev = {r["para_id"]: r for r in first.paragraphs}
    assert "ஆஷ்வாண்டன்" in prev["c0.p2"]["final_text"]

    chapters["1"]["content"] = "Sleep is the only recovery tool, says Noakes.\n\n---"
    deps2, _ = make()
    deps2.llm.responders["entities"] = ents
    deps2.llm.responders["renders"] = renders_v({"Aschwanden": "அஷ்வண்டன்", "Noakes": "நோக்ஸ்"})
    second = engine.translate_book(
        deps2, linear_id="B1", title="Good to Go", author="C A", chapters=chapters, lang="tamil", prev=prev,
        cache=engine.WorkCache(None), prev_scores=first.scores)
    assert [c for c in deps2.llm.calls if c[1].startswith("renders")]          # renders were re-asked
    by = {r["para_id"]: r for r in second.paragraphs}
    assert by["c0.p2"]["final_text"] == prev["c0.p2"]["final_text"]
    assert second.scores["renders"]["Aschwanden"] == "ஆஷ்வாண்டன்"            # base render wins
    assert "நோக்ஸ்" in by["c1.p1"]["final_text"]                              # new entity gets new render
    assert not [r for r in second.reasons if ":entity:" in r], second.reasons


def test_partial_rerun_keeps_base_glossary_target(make, chapters):
    deps, _ = make()
    first = run(deps, chapters)
    prev = {r["para_id"]: r for r in first.paragraphs}
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    deps2, _ = make()
    scores = {**first.scores, "glossary_slice": {"recovery": "மீட்டெடுப்பு", "gone": "x"}}
    out = engine.translate_book(deps2, linear_id="B1", title="Good to Go", author="C A", chapters=chapters,
                                lang="tamil", prev=prev, cache=engine.WorkCache(None), prev_scores=scores)
    assert out.scores["glossary_slice"] == {"recovery": "மீட்டெடுப்பு"}
