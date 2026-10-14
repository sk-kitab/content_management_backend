import json

from source.services.translation.languages import get
from source.services.translation_v2 import postedit, refine
from tests.translation_v2.fakes import FakeLLM


def payload(prompt):
    return json.loads(prompt.split("INPUT:\n", 1)[1])


ROWS = [{"id": "c1.p0", "english": "Title", "draft": "தலைப்பு", "editable": False},
        {"id": "c1.p1", "english": "Body one.", "draft": "உடல் ஒன்று.", "editable": True},
        {"id": "c1.p2", "english": "Body two.", "draft": "உடல் இரண்டு.", "editable": True}]


def test_postedit_returns_editable_only():
    llm = FakeLLM({"postedit": lambda p, s: {"paragraphs": {r["id"]: r["draft"] + "!" for r in payload(p)["paragraphs"] if r["editable"]}}})
    out = postedit.postedit_chapter(llm, get("tamil"), ROWS, {"body": "உடல்"}, {"X": "X"}, tag="postedit|b|tamil|c1")
    assert out == {"paragraphs": {"c1.p1": "உடல் ஒன்று.!", "c1.p2": "உடல் இரண்டு.!"}, "fallback": False}
    p = payload(llm.calls[0][2])
    assert p["glossary"] == {"body": "உடல்"} and p["entities"] == {"X": "X"}


def test_postedit_system_prompt_has_register_rule():
    seen = {}

    def responder(p, s):
        seen["system"] = s
        return {"paragraphs": {"c1.p1": "a", "c1.p2": "b"}}

    postedit.postedit_chapter(FakeLLM({"postedit": responder}), get("tamil"), ROWS, {}, {}, tag="postedit|b|tamil|c1")
    assert "simple, warm, spoken" in seen["system"] and "Tamil" in seen["system"]


def test_postedit_id_mismatch_retries_then_falls_back():
    llm = FakeLLM({"postedit": lambda p, s: {"paragraphs": {"c1.p1": "only one"}}})
    out = postedit.postedit_chapter(llm, get("tamil"), ROWS, {}, {}, tag="postedit|b|tamil|c1")
    assert out == {"paragraphs": {"c1.p1": "உடல் ஒன்று.", "c1.p2": "உடல் இரண்டு."}, "fallback": True}
    assert len(llm.calls) == 2


def test_refine_touches_only_flagged_ids():
    rows = [{"id": "c1.p2", "english": "Body two.", "current": "தவறு", "problems": ["major accuracy: தவறு -> சரி"]}]
    llm = FakeLLM({"refine": lambda p, s: {"paragraphs": {"c1.p2": "சரி", "c1.p1": "should be ignored"}}})
    assert refine.refine_chapter(llm, get("tamil"), rows, {}, {}, tag="refine|b|tamil|c1") == {"c1.p2": "சரி"}


def test_refine_empty_rows_makes_no_call():
    llm = FakeLLM({})
    assert refine.refine_chapter(llm, get("tamil"), [], {}, {}, tag="refine|b|tamil|c1") == {}
    assert llm.calls == []
