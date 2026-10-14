import json

import pytest

from source.services.translation.llm import CostMeter
from source.services.translation_v2 import engine, translate
from source.services.translation_v2.config import BACKTRANSLATE_MODEL
from tests.translation_v2.fakes import FakeEmbedder, FakeLLM, tamilise


def payload(prompt):
    return json.loads(prompt.split("INPUT:\n", 1)[1])


def fake_translate(p, s):
    d = payload(p)
    return {"paragraphs": {r["id"]: tamilise(r["english"], d["entities"]) + " மீட்பு"
                           for r in d["paragraphs"] if r["editable"]}}


def fake_backtranslate(p, s):
    return {"paragraphs": {pid: "back translated text" for pid in payload(p)["paragraphs"]}}


def calls(deps, step):
    return [c for c in deps.llm.calls if c[1].startswith(step + "|")]


def translated_ids(deps):
    """Editable ids of each translate call, in call order."""
    return [[r["id"] for r in payload(c[2])["paragraphs"] if r["editable"]] for c in calls(deps, "translate")]


def responders(judge=None, refine=None):
    return {
        "entities": lambda p, s: {"entities": [{"text": "Gatorade", "type": "brand"}], "concepts": ["recovery"]},
        "glossary": lambda p, s: {"terms": {"recovery": "மீட்பு"}},
        "renders": lambda p, s: {"items": {}},
        "translate": fake_translate,
        "backtranslate": fake_backtranslate,
        "judge": judge or (lambda p, s: {"issues": []}),
        "refine": refine or (lambda p, s: {"paragraphs": {}}),
    }


@pytest.fixture
def make(tmp_path):
    def _make(judge=None, refine=None, embed=(1.0, 0.0)):
        meter = CostMeter()
        return engine.Deps(llm=FakeLLM(responders(judge, refine), meter=meter), embedder=FakeEmbedder(embed),
                           meter=meter, glossary_dir=tmp_path / "g", entity_dir=tmp_path / "e",
                           work_dir=tmp_path / "w")
    return _make


def run(deps, chapters, prev=None, cache=None):
    return engine.translate_book(deps, linear_id="B1", title="Good to Go", author="C A", chapters=chapters,
                                 lang="tamil", prev=prev, cache=cache or engine.WorkCache(None))


def test_fresh_run_translates_all_and_is_ready(make, chapters):
    deps = make()
    out = run(deps, chapters)
    assert out.status == "ready", out.reasons
    ids = [r["para_id"] for r in out.paragraphs]
    assert ids == ["c0.p0", "c0.p1", "c0.p2", "c1.p0", "c1.p1", "c1.p2", "c2.p0", "c2.p1"]
    by = {r["para_id"]: r for r in out.paragraphs}
    assert by["c0.p2"]["final_text"].startswith("Gatorade")          # entity written as its render
    assert by["c0.p2"]["draft_text"] == by["c0.p2"]["final_text"]    # not refined: draft is final
    assert by["c1.p2"]["final_text"] == "" and by["c2.p0"]["final_text"] == ""   # verbatim / structural
    assert out.summary_chapters["1"]["content"].endswith("\n\n---")
    assert all(payload(c[2])["entities"]["Gatorade"] == "Gatorade" for c in calls(deps, "translate"))
    assert len(calls(deps, "translate")) == 3                        # one call per chapter with work
    assert {c[1] for c in calls(deps, "backtranslate")} == {"backtranslate|B1|tamil"}
    assert deps.llm.models["backtranslate|B1|tamil"] == BACKTRANSLATE_MODEL
    assert out.scores["glossary_pct"] == 100.0 and out.scores["mqm"] == 100.0
    assert out.title == "Good to Go"      # fake renders return no transliteration, so "both" falls back to the title


def test_stale_rerun_translates_only_changed_paragraph(make, chapters):
    deps = make()
    first = run(deps, chapters)
    prev = {r["para_id"]: r for r in first.paragraphs}
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    deps2 = make()
    second = run(deps2, chapters, prev=prev)
    assert translated_ids(deps2) == [["c1.p1"]]
    tc = calls(deps2, "translate")
    assert tc[0][1] == "translate|B1|tamil|c1"
    context = {r["id"]: r["current"] for r in payload(tc[0][2])["paragraphs"] if not r["editable"]}
    assert context and all(context[i] == prev[i]["final_text"] for i in context)   # unchanged rows as context
    by = {r["para_id"]: r for r in second.paragraphs}
    assert by["c0.p1"]["final_text"] == prev["c0.p1"]["final_text"]
    assert by["c0.p1"]["draft_text"] == prev["c0.p1"]["draft_text"]


def test_major_issue_triggers_refine_and_rejudge_of_that_paragraph_only(make, chapters):
    calls = {"judge": []}

    def judge(p, s):
        ids = payload(p)["judge_ids"]
        calls["judge"].append(ids)
        if len(calls["judge"]) == 1 and "c0.p1" in ids:
            return {"issues": [{"para_id": "c0.p1", "category": "accuracy", "severity": "major", "quote": "q", "fix": "f"}]}
        return {"issues": []}

    deps = make(judge=judge, refine=lambda p, s: {"paragraphs": {"c0.p1": "சரி 3 1 மீட்பு"}})
    out = run(deps, chapters)
    by = {r["para_id"]: r for r in out.paragraphs}
    assert by["c0.p1"]["refined"] and by["c0.p1"]["final_text"] == "சரி 3 1 மீட்பு"
    assert by["c0.p1"]["draft_text"] != by["c0.p1"]["final_text"]       # draft keeps the pre-refine text
    assert calls["judge"][-1] == ["c0.p1"]
    assert out.status == "ready", out.reasons


def test_low_drift_flags_needs_review_after_refine(make, chapters):
    deps = make(embed=(1.0, 0.0))
    deps.embedder.embed = lambda texts: [[1.0, 0.0]] * (len(texts) // 2) + [[0.0, 1.0]] * (len(texts) // 2)
    out = run(deps, chapters)
    assert out.status == "needs_review" and any(r.startswith("drift<0.75:") for r in out.reasons)


def test_translation_failure_raises_and_is_not_cached(make, chapters, tmp_path):
    deps = make()
    deps.llm.responders["translate"] = lambda p, s: {"paragraphs": {}}
    cache = engine.WorkCache(tmp_path / "wc")
    with pytest.raises(translate.TranslationError):
        run(deps, chapters, cache=cache)
    assert not list((tmp_path / "wc").glob("translate.*"))


def test_work_cache_resumes_without_api_calls(make, chapters, tmp_path):
    deps = make()
    cache = engine.WorkCache(tmp_path / "wc")
    run(deps, chapters, cache=cache)
    assert calls(deps, "translate") and calls(deps, "backtranslate")
    deps2 = make()
    run(deps2, chapters, cache=cache)
    assert not calls(deps2, "translate") and not calls(deps2, "backtranslate") and not calls(deps2, "judge")
    cache.clear()
    assert not (tmp_path / "wc").exists()


def test_pair_cost_sums_only_that_pair():
    m = CostMeter()
    m.add("translate|B1|tamil|c0", "gemini-2.5-pro", 1000, 0, 0)
    m.add("translate|B1|odia|c0", "gemini-2.5-pro", 1000, 0, 0)
    m.add("entities|B1|*", "gemini-2.5-pro", 1000, 0, 0)
    assert engine.pair_cost(m, "B1", "tamil") == pytest.approx(1000 * 1.25 / 1e6)


def test_unchanged_paragraph_failure_still_gates_partial_rerun(make, chapters):
    import re
    deps = make()
    base = deps.llm.responders["translate"]

    def bad(p, s):
        out = base(p, s)
        if "c0.p1" in out["paragraphs"]:
            out["paragraphs"]["c0.p1"] = re.sub(r"\d", "", out["paragraphs"]["c0.p1"])
        return out

    deps.llm.responders["translate"] = bad
    first = run(deps, chapters)
    by = {r["para_id"]: r for r in first.paragraphs}
    assert any(r.startswith("para:c0.p1:numbers") for r in first.reasons), first.reasons
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    deps2 = make()
    second = run(deps2, chapters, prev=by)
    assert second.status == "needs_review"
    assert any(r.startswith("para:c0.p1:numbers") for r in second.reasons), second.reasons


def test_failed_judge_not_cached(make, chapters, tmp_path):
    from source.services.translation.llm import LLMError

    def boom(p, s):
        raise LLMError("x")

    deps = make(judge=boom)
    cache = engine.WorkCache(tmp_path / "wc")
    out = run(deps, chapters, cache=cache)
    assert any(r.startswith("unjudged:") for r in out.reasons) or out.scores["unjudged"]
    deps2 = make()
    out2 = run(deps2, chapters, cache=cache)
    assert [c for c in deps2.llm.calls if c[1].startswith("judge")]
    assert out2.scores["unjudged"] == [] and not any(r.startswith("unjudged:") for r in out2.reasons)


def test_corrupt_cache_file_is_a_miss(make, chapters, tmp_path):
    (tmp_path / "wc").mkdir()
    (tmp_path / "wc" / "translate.0.json").write_text("{trunc", encoding="utf-8")
    deps = make()
    out = run(deps, chapters, cache=engine.WorkCache(tmp_path / "wc"))
    assert out.paragraphs and translated_ids(deps)[0] == ["c0.p0", "c0.p1", "c0.p2"]
    assert not list((tmp_path / "wc").glob("*.tmp"))


def test_partial_rerun_judges_only_working_ids(make, chapters):
    deps = make()
    first = run(deps, chapters)
    prev = {r["para_id"]: r for r in first.paragraphs}
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    seen = []

    def judge(p, s):
        seen.append(payload(p)["judge_ids"])
        return {"issues": []}

    deps2 = make(judge=judge)
    run(deps2, chapters, prev=prev)
    assert seen[0] == ["c1.p1"]


def test_unjudged_carries_forward_and_is_rejudged(make, chapters):
    from source.services.translation.llm import LLMError

    def boom(p, s):
        raise LLMError("x")

    deps = make(judge=boom)
    first = run(deps, chapters)
    assert first.scores["unjudged"] == sorted(set(first.scores["unjudged"]))
    by = {r["para_id"]: r for r in first.paragraphs}
    assert by["c0.p1"]["issues"] is None
    prev = {k: dict(v, issues=([] if k != "c0.p1" else None)) for k, v in by.items()}
    seen = []

    def judge(p, s):
        seen.append(payload(p)["judge_ids"])
        return {"issues": []}

    deps2 = make(judge=judge)
    out = run(deps2, chapters, prev=prev)
    assert translated_ids(deps2) == [] and seen == [["c0.p1"]]
    assert out.scores["unjudged"] == []


def test_build_deps_requires_anthropic_key(monkeypatch):
    monkeypatch.setattr(engine, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        engine.build_deps()


def test_scores_record_judge_model_renders_and_glossary(make, chapters):
    deps = make()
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
    deps = make()
    deps.llm.responders["entities"] = ents
    deps.llm.responders["renders"] = renders_v({"Aschwanden": "ஆஷ்வாண்டன்"})
    first = run(deps, chapters)
    assert first.scores["renders"]["Aschwanden"] == "ஆஷ்வாண்டன்"
    prev = {r["para_id"]: r for r in first.paragraphs}
    assert "ஆஷ்வாண்டன்" in prev["c0.p2"]["final_text"]

    chapters["1"]["content"] = "Sleep is the only recovery tool, says Noakes.\n\n---"
    deps2 = make()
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
    deps = make()
    first = run(deps, chapters)
    prev = {r["para_id"]: r for r in first.paragraphs}
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    deps2 = make()
    scores = {**first.scores, "glossary_slice": {"recovery": "மீட்டெடுப்பு", "gone": "x"}}
    out = engine.translate_book(deps2, linear_id="B1", title="Good to Go", author="C A", chapters=chapters,
                                lang="tamil", prev=prev, cache=engine.WorkCache(None), prev_scores=scores)
    assert out.scores["glossary_slice"] == {"recovery": "மீட்டெடுப்பு"}


def test_unmeasured_drift_of_changed_paragraph_is_none_not_the_base_value(make, chapters):
    deps = make()
    first = run(deps, chapters)
    prev = {r["para_id"]: r for r in first.paragraphs}
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    deps2 = make()
    deps2.llm.responders["backtranslate"] = lambda p, s: {"paragraphs": {}}
    out = run(deps2, chapters, prev=prev)
    by = {r["para_id"]: r for r in out.paragraphs}
    assert prev["c1.p1"]["drift"] is not None
    assert out.status == "needs_review" and "drift_unmeasured:c1.p1" in out.reasons
    assert by["c1.p1"]["drift"] is None and by["c1.p1"]["back_translation"] is None
    assert by["c0.p1"]["drift"] == prev["c0.p1"]["drift"]                     # unchanged: carried
    assert len(calls(deps2, "backtranslate")) == 2                            # one retry, then unmeasured


def test_backtranslation_outage_gates_needs_review(make, chapters):
    from source.services.translation.llm import LLMError

    def boom(p, s):
        raise LLMError("503")

    deps = make()
    deps.llm.responders["backtranslate"] = boom
    out = run(deps, chapters)
    unmeasured = sorted(r.split(":", 1)[1] for r in out.reasons if r.startswith("drift_unmeasured:"))
    assert out.status == "needs_review"
    assert unmeasured == sorted(r["para_id"] for r in out.paragraphs if r["final_text"])


def test_partial_rerun_remeasures_carried_paragraph_without_drift(make, chapters):
    deps = make()
    first = run(deps, chapters)
    prev = {k: dict(v, drift=None if k == "c0.p1" else v["drift"]) for k, v in
            ((r["para_id"], r) for r in first.paragraphs)}
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    deps2 = make()
    out = run(deps2, chapters, prev=prev)
    sent = sorted(pid for c in calls(deps2, "backtranslate") for pid in payload(c[2])["paragraphs"])
    assert sent == ["c0.p1", "c1.p1"]
    assert {r["para_id"]: r for r in out.paragraphs}["c0.p1"]["drift"] == 1.0
    assert out.status == "ready", out.reasons


def test_run_records_translation_error_as_failed_without_neon(make, chapters, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from source.services.translation_v2 import store

    saved = []

    class Session:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *exc):
            return False

    async def load_english(s, lid):
        return SimpleNamespace(title="Good to Go", author="C A", summary_chapters=chapters)

    async def latest(s, lid, lang, statuses=None):
        return None

    async def save_failed(s, **kw):
        saved.append(kw)
        return SimpleNamespace(version=1)

    monkeypatch.setattr(store, "load_english", load_english)
    monkeypatch.setattr(store, "latest", latest)
    monkeypatch.setattr(store, "save_failed", save_failed)
    deps = make()
    deps.llm.responders["translate"] = lambda p, s: {"paragraphs": {}}
    r = asyncio.run(engine.run(Session, deps, "B1", "tamil"))
    assert r.status == "failed" and r.version == 1 and "Gemini translation failed" in r.reasons[0]
    assert [x["reason"] for x in saved] == r.reasons and saved[0]["cost_usd"] > 0
