from source.services.translation.languages import get
from source.services.translation_v2 import refine
from tests.translation_v2.fakes import FakeLLM


def test_refine_touches_only_flagged_ids():
    rows = [{"id": "c1.p2", "english": "Body two.", "current": "தவறு", "problems": ["major accuracy: தவறு -> சரி"]}]
    llm = FakeLLM({"refine": lambda p, s: {"paragraphs": {"c1.p2": "சரி", "c1.p1": "should be ignored"}}})
    assert refine.refine_chapter(llm, get("tamil"), rows, {}, {}, tag="refine|b|tamil|c1") == {"c1.p2": "சரி"}


def test_refine_system_prompt_overrides_the_chapter_array_format():
    seen = {}

    def responder(p, s):
        seen["system"] = s
        return {"paragraphs": {}}

    rows = [{"id": "c1.p2", "english": "Body two.", "current": "தவறு", "problems": ["x"]}]
    refine.refine_chapter(FakeLLM({"refine": responder}), get("tamil"), rows, {}, {}, tag="refine|b|tamil|c1")
    assert "This replaces the Input/Output format above" in seen["system"]


def test_refine_empty_rows_makes_no_call():
    llm = FakeLLM({})
    assert refine.refine_chapter(llm, get("tamil"), [], {}, {}, tag="refine|b|tamil|c1") == {}
    assert llm.calls == []
