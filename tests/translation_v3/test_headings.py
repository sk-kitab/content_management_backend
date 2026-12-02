import pytest

from source.services.translation_v3 import config, headings as h


def build(lang, m=3):
    spec_words = {"tamil": "தலைப்பு", "marathi": "शीर्षक", "gujarati": "શીર્ષક", "bengali": "শিরোনাম",
                  "odia": "ଶୀର୍ଷକ", "telugu": "శీర్షిక", "kannada": "ಶೀರ್ಷಿಕೆ", "malayalam": "തലക്കെട്ട്"}[lang]
    return ([h.intro_heading(lang, spec_words)] + [h.key_idea_heading(lang, i, m, spec_words) for i in range(1, m + 1)]
            + [h.conclusion_heading(lang)])


@pytest.mark.parametrize("lang", config.DEFAULT_LANGUAGES)
def test_standard_shape_passes(lang):
    assert h.validate(build(lang), lang) == []


def test_all_languages_have_labels_and_no_label_is_retired_one():
    assert set(h.LABELS) == set(config.DEFAULT_LANGUAGES)
    for lang, lab in h.LABELS.items():
        assert lab.conclusion != h.RETIRED_CONCLUSIONS[lang]


def test_wrong_numbering_total_and_missing_conclusion():
    hs = build("tamil")
    hs[2] = h.key_idea_heading("tamil", 5, 3, "தலைப்பு")
    assert any("numbered 5" in e for e in h.validate(hs, "tamil"))
    hs = build("tamil"); hs[1] = h.key_idea_heading("tamil", 1, 9, "தலைப்பு")
    assert any("M=9" in e for e in h.validate(hs, "tamil"))
    hs = build("tamil")[:-1] + ["### இறுதி முக்கியக் கருத்துச் சுருக்கம்"]
    assert any("conclusion must be" in e for e in h.validate(hs, "tamil"))


def test_trailing_stop_english_and_foreign_script_in_heading():
    hs = build("marathi"); hs[1] = h.key_idea_heading("marathi", 1, 3, "शीर्षक।")
    assert any("danda" in e for e in h.validate(hs, "marathi"))
    hs = build("tamil"); hs[1] = h.key_idea_heading("tamil", 1, 3, "Tend Your Garden")
    assert any("English letters" in e for e in h.validate(hs, "tamil"))
    hs = build("kannada"); hs[1] = h.key_idea_heading("kannada", 1, 3, "ಶೀರ್ಷಿಕೆ પડદે")
    assert any("another script" in e for e in h.validate(hs, "kannada"))


def test_intro_needs_headline_and_word_limit():
    hs = build("odia"); hs[0] = "### ଆପଣ କ'ଣ ଶିଖିବେ?"
    assert any("intro must be" in e for e in h.validate(hs, "odia"))
    hs = build("odia"); hs[0] = h.intro_heading("odia", " ".join(["ଶୀର୍ଷକ"] * 13))
    assert any("over 12 words" in e for e in h.validate(hs, "odia"))
