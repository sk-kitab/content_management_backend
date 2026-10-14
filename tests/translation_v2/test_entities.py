from source.services.translation.languages import get
from source.services.translation_v2 import entities, glossary
from tests.translation_v2.fakes import FakeLLM

TEXT = "Gatorade and Ice baths. Christie Aschwanden studied hyponatremia in Boston. Unicorn Dust."
EXTRACT = {"entities": [{"text": "Gatorade", "type": "brand"}, {"text": "Christie Aschwanden", "type": "person"},
                        {"text": "hyponatremia", "type": "term"}, {"text": "Boston", "type": "place"},
                        {"text": "Not In Text", "type": "brand"}, {"text": "Ice", "type": "weird"}],
           "concepts": ["recovery", "overtraining"]}


def test_extract_filters_and_caches(tmp_path):
    llm = FakeLLM({"entities": lambda p, s: EXTRACT})
    a = entities.extract(llm, "B1", "Good to Go", "Christie Aschwanden", TEXT, tmp_path, tag="entities|B1|*")
    texts = [e["text"] for e in a.entities]
    assert "Not In Text" not in texts and "Ice" not in texts      # hallucinated / unknown type dropped
    assert a.concepts == ["recovery", "overtraining"]
    b = entities.extract(llm, "B1", "Good to Go", "Christie Aschwanden", TEXT, tmp_path, tag="entities|B1|*")
    assert b == a and len(llm.calls) == 1
    assert a.mask_texts()[-1] == "Good to Go"


def test_renders_apply_rules_and_overrides(tmp_path):
    ents = entities.BookEntities("Good to Go", "Christie Aschwanden",
                                 [{"text": "Gatorade", "type": "brand"}, {"text": "Boston", "type": "place"},
                                  {"text": "hyponatremia", "type": "term"}], [])
    g = glossary.Glossary("tamil", dict(glossary.DEFAULT_RULES),
                          {"hyponatremia": {"target": "ஹைபோநெட்ரீமியா"}}, {"Boston": {"render": "பாஸ்டன் நகரம்"}})
    llm = FakeLLM({"renders": lambda p, s: {"items": {
        "Good to Go": {"translit": "குட் டு கோ", "native": ""},
        "Christie Aschwanden": {"translit": "கிறிஸ்டி ஆஷ்வாண்டன்", "native": ""},
        "Gatorade": {"translit": "கேடோரேட்", "native": ""},
        "Boston": {"translit": "பாஸ்டன்", "native": ""},
        "hyponatremia": {"translit": "ஹைபோ", "native": "குறை சோடியம்"}}}})
    r = entities.renders(llm, ents, get("tamil"), g, tmp_path, "B1", tag="renders|B1|tamil")
    assert r == {"Good to Go": "Good to Go (குட் டு கோ)", "Christie Aschwanden": "கிறிஸ்டி ஆஷ்வாண்டன்",
                 "Gatorade": "Gatorade", "Boston": "பாஸ்டன் நகரம்", "hyponatremia": "ஹைபோநெட்ரீமியா"}
    assert entities.latin_words(r.values()) == {"good", "to", "go", "gatorade"}


def test_renders_fall_back_to_source_when_llm_omits(tmp_path):
    ents = entities.BookEntities("T", None, [{"text": "Zed", "type": "person"}], [])
    llm = FakeLLM({"renders": lambda p, s: {"items": {}}})
    r = entities.renders(llm, ents, get("tamil"), glossary.Glossary("tamil"), tmp_path, "B2", tag="renders|B2|tamil")
    assert r == {"T": "T", "Zed": "Zed"}
