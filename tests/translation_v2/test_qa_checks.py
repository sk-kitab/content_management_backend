from source.services.translation.languages import get
from source.services.translation_v2 import embed, qa


def test_numbers_normalise_native_digits():
    assert qa.numbers("௩ days, 2:04 and १०") == ["3", "2", "04", "10"]


def test_para_failures_clean():
    assert qa.para_failures("Gatorade has 3 parts.", "Gatorade இல் 3 பகுதிகள்.", ["Gatorade"], {"gatorade"}) == []


def test_para_failures_each_kind():
    f = qa.para_failures("Gatorade has 3 parts.", "இல் 4 பகுதிகள் window.", ["Gatorade"], {"gatorade"})
    assert "entity:Gatorade" in f and "numbers" in f and "english:window" in f
    assert qa.para_failures("Text.", "  ", [], set()) == ["empty"]


def test_acronyms_are_not_leftover_english():
    assert qa.para_failures("Use GPS.", "GPS பயன்படுத்து.", [], set()) == []


def test_book_checks_allow_whitelisted_latin():
    tamil = get("tamil")
    text = "Gatorade ஒரு பானம். " * 30
    res = {r.name: r for r in qa.book_checks(text, tamil, {"gatorade"}, ["c0.p1"], ["c0.p1"])}
    assert res["leftover_english"].passed and res["script_purity"].passed and res["paragraph_ids"].passed


def test_book_checks_paragraph_ids_mismatch():
    res = {r.name: r for r in qa.book_checks("உரை.", get("tamil"), set(), ["c0.p1", "c0.p2"], ["c0.p1"])}
    assert not res["paragraph_ids"].passed and res["paragraph_ids"].hard


def test_glossary_adherence():
    gs = {"ego": "அகங்காரம்", "habit": "பழக்கம்"}
    pairs = [("Your ego grows.", "உங்கள் அகங்காரம் வளர்கிறது."), ("A habit and ego.", "ஒரு பழக்கம்.")]
    # 3 term occurrences in the sources (ego, habit, ego); 2 render correctly -> 66.67
    assert qa.glossary_adherence(pairs, gs) == 66.67
    assert qa.glossary_adherence([("nothing", "ஒன்றுமில்லை")], gs) == 100.0


def test_cosine():
    assert embed.cosine([1, 0], [1, 0]) == 1.0 and embed.cosine([1, 0], [0, 1]) == 0.0
    assert embed.cosine([0, 0], [1, 0]) == 0.0
