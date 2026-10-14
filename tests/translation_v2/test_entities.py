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
    assert a.texts()[-1] == "Good to Go"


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


def test_extract_recalls_llm_when_english_text_changes(tmp_path):
    llm = FakeLLM({"entities": lambda p, s: EXTRACT})
    entities.extract(llm, "B4", "Good to Go", "Christie Aschwanden", TEXT, tmp_path, tag="entities|B4|*")
    entities.extract(llm, "B4", "Good to Go", "Christie Aschwanden", TEXT, tmp_path, tag="entities|B4|*")
    assert len(llm.calls) == 1
    entities.extract(llm, "B4", "Good to Go", "Christie Aschwanden", TEXT + " Gatorade again.", tmp_path,
                     tag="entities|B4|*")
    assert len(llm.calls) == 2


def test_renders_recall_llm_when_entity_added(tmp_path):
    base = entities.BookEntities("T", None, [{"text": "Gatorade", "type": "brand"}], [])
    grown = entities.BookEntities("T", None, [{"text": "Gatorade", "type": "brand"},
                                              {"text": "Boston", "type": "place"}], [])
    llm = FakeLLM({"renders": lambda p, s: {"items": {
        "T": {"translit": "டி", "native": ""}, "Gatorade": {"translit": "கேடோரேட்", "native": ""},
        "Boston": {"translit": "பாஸ்டன்", "native": ""}}}})
    entities.renders(llm, base, get("tamil"), glossary.Glossary("tamil"), tmp_path, "B5", tag="renders|B5|tamil")
    r = entities.renders(llm, grown, get("tamil"), glossary.Glossary("tamil"), tmp_path, "B5",
                         tag="renders|B5|tamil")
    assert len(llm.calls) == 2
    assert r["Boston"] == "பாஸ்டன்"


def test_extract_ignores_malformed_llm_entries(tmp_path):
    bad = {"entities": ["Gatorade", {"text": 5, "type": "brand"}], "concepts": "x"}
    llm = FakeLLM({"entities": lambda p, s: bad})
    a = entities.extract(llm, "B6", "T", None, TEXT, tmp_path, tag="entities|B6|*")
    assert a.entities == [] and a.concepts == []


def test_renders_fall_back_when_items_malformed(tmp_path):
    ents = entities.BookEntities("T", None, [{"text": "Zed", "type": "person"}], [])
    llm = FakeLLM({"renders": lambda p, s: {"items": ["bad"]}})
    r = entities.renders(llm, ents, get("tamil"), glossary.Glossary("tamil"), tmp_path, "B7", tag="renders|B7|tamil")
    assert r == {"T": "T", "Zed": "Zed"}


def test_parallel_extract_same_book_calls_llm_once(tmp_path):
    import threading
    import time

    def slow(p, s):
        time.sleep(0.2)
        return EXTRACT

    llm = FakeLLM({"entities": slow})
    results = []

    def go():
        results.append(entities.extract(llm, "B8", "Good to Go", "Christie Aschwanden", TEXT, tmp_path,
                                         tag="entities|B8|*"))

    ts = [threading.Thread(target=go) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(llm.calls) == 1 and results[0] == results[1]
    assert not list(tmp_path.glob("*.tmp"))


def test_truncated_entity_cache_is_a_miss(tmp_path):
    (tmp_path / "B9.json").write_text("{trunc", encoding="utf-8")
    llm = FakeLLM({"entities": lambda p, s: EXTRACT})
    a = entities.extract(llm, "B9", "Good to Go", "Christie Aschwanden", TEXT, tmp_path, tag="entities|B9|*")
    assert a.concepts == ["recovery", "overtraining"] and len(llm.calls) == 1


def test_present():
    assert entities.present("Drink Gatorade, skip Ice baths", ["Ice", "Gatorade", "Iceland"]) == ["Gatorade", "Ice"]


def test_present_longest_match_and_word_bounds():
    text = "NSF Certified for Sport, not NSF alone. Iceland is nice."
    assert entities.present(text, ["NSF", "NSF Certified for Sport", "Ice"]) == ["NSF Certified for Sport", "NSF"]
    assert entities.present("plain", []) == []
