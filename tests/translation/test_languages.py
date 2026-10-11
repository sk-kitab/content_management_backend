# backend/tests/translation/test_languages.py
import dataclasses

import pytest

from source.services.translation.languages import LANGUAGES, LanguageSpec, get

ALL = ["hindi", "marathi", "gujarati", "bengali", "odia", "tamil", "telugu", "kannada", "malayalam"]


def test_all_nine_languages_present():
    assert sorted(LANGUAGES) == sorted(ALL)


@pytest.mark.parametrize("key", ALL)
def test_every_field_filled(key):
    spec = LANGUAGES[key]
    for f in dataclasses.fields(LanguageSpec):
        if f.name in ("avoid_use", "leak_words"):
            continue
        assert getattr(spec, f.name), f"{key}.{f.name} is empty"
    assert "{x}" in spec.key_idea_heading and "{y}" in spec.key_idea_heading
    assert spec.sentence_end in ("।", ".")


def test_script_ranges_do_not_overlap_except_devanagari_pair():
    specs = list(LANGUAGES.values())
    for i, a in enumerate(specs):
        for b in specs[i + 1:]:
            overlap = a.script_range[0] <= b.script_range[1] and b.script_range[0] <= a.script_range[1]
            if {a.key, b.key} == {"hindi", "marathi"}:
                assert overlap
            else:
                assert not overlap, f"{a.key} overlaps {b.key}"


@pytest.mark.parametrize("key", ALL)
def test_heading_regex_matches_formatted_heading(key):
    spec = LANGUAGES[key]
    m = spec.key_idea_regex().search("xx " + spec.format_key_idea(2, 7) + " yy")
    assert m and m["x"] == "2" and m["y"] == "7"


def test_heading_regex_accepts_native_digits():
    hi = get("hindi")
    m = hi.key_idea_regex().search("मुख्य विचार ६ में से १")
    assert m and int(m["x"]) == 1 and int(m["y"]) == 6
    ta = get("tamil")
    assert ta.key_idea_regex().search("முக்கிய கருத்து ௧ / ௬")


def test_heading_regex_is_tolerant_of_space_around_separator():
    ta = get("tamil")
    for h in ("முக்கிய கருத்து 1/7", "முக்கிய கருத்து 1 /7", "முக்கிய கருத்து 1 / 7"):
        m = ta.key_idea_regex().search(h)
        assert m and m["x"] == "1" and m["y"] == "7", h
    assert not ta.key_idea_regex().search("முக்கியகருத்து 1 / 7")


def test_in_script():
    assert get("tamil").in_script("த") and not get("tamil").in_script("a")
    assert get("marathi").in_script("म")


def test_marathi_has_hindi_leak_words():
    assert "है" in get("marathi").leak_words


def test_get_unknown_raises():
    with pytest.raises(KeyError):
        get("klingon")
