# backend/tests/translation/test_checks.py
from source.services.translation import checks
from source.services.translation.languages import get

TA, MR = get("tamil"), get("marathi")
TA_PARA = "நீங்கள் ஒவ்வொரு நாளும் சிறிய பழக்கங்களை மாற்றலாம். இது உங்கள் வாழ்க்கையை மாற்றும்."

EN = [
    {"chapter": "1", "title": "What you'll learn: habits", "content": "Intro para.\n\nSecond para."},
    {"chapter": "2", "title": "Key Idea 1 of 1: Small steps", "content": "Body one.\n\nBody two."},
    {"chapter": "3", "title": "Final Summary", "content": "Wrap up.\n\nEnd."},
]


def _ta_chapters():
    return [
        {"chapter": "1", "title": f"{TA.learn_heading}: பழக்கங்கள்", "content": f"{TA_PARA}\n\n{TA_PARA}"},
        {"chapter": "2", "title": f"{TA.format_key_idea(1, 1)}: சிறிய படிகள்", "content": f"{TA_PARA}\n\n{TA_PARA}"},
        {"chapter": "3", "title": TA.final_heading, "content": f"{TA_PARA}\n\n{TA_PARA}"},
    ]


def test_pure_tamil_passes_all_hard_checks():
    results = checks.run_checks_route_a(EN, _ta_chapters(), TA)
    assert checks.checks_passed(results), checks.to_json(results)


def test_english_sentence_fails_purity_or_leftover():
    tr = _ta_chapters()
    tr[1]["content"] += "\n\nThis sentence was never translated into Tamil at all, sadly."
    results = {r.name: r for r in checks.run_checks_route_a(EN, tr, TA)}
    assert not results["leftover_english"].passed
    assert not checks.checks_passed(list(results.values()))


def test_acronyms_do_not_fail_leftover_english():
    r = checks.leftover_english(f"{TA_PARA} DNA மற்றும் ADHD, CO2 அளவு.")
    assert r.passed, r.detail


def test_missing_or_reordered_chapter_fails_structure():
    tr = _ta_chapters()
    tr[0], tr[1] = tr[1], tr[0]
    structure = [r for r in checks.structure_route_a(EN, tr, TA) if r.name == "structure"][0]
    assert not structure.passed
    assert not [r for r in checks.structure_route_a(EN, _ta_chapters()[:2], TA) if r.name == "structure"][0].passed


def test_missing_key_idea_heading_is_a_soft_flag_not_a_hard_fail():
    tr = _ta_chapters()
    tr[1]["title"] = "சிறிய படிகள்"
    res = {r.name: r for r in checks.structure_route_a(EN, tr, TA)}
    assert res["structure"].passed
    assert not res["headings"].passed and not res["headings"].hard
    assert checks.checks_passed(list(res.values()))


def test_hindi_short_final_heading_flags_headings_only():
    hi = get("hindi")
    para = "आप हर दिन छोटी आदतें बदल सकते हैं।\n\nयह आपकी ज़िंदगी बदल देगा।"
    tr = [{"chapter": "1", "title": f"{hi.learn_heading}: आदतें", "content": para},
          {"chapter": "2", "title": f"{hi.format_key_idea(1, 1)}: छोटे कदम", "content": para},
          {"chapter": "3", "title": "अंतिम सारांश", "content": para}]
    res = {r.name: r for r in checks.structure_route_a(EN, tr, hi)}
    assert res["structure"].passed
    assert not res["headings"].passed and not res["headings"].hard


def test_correct_headings_pass_headings_check():
    res = {r.name: r for r in checks.structure_route_a(EN, _ta_chapters(), TA)}
    assert res["headings"].passed


def test_chapter_kind_final_needs_final_summary_wording():
    assert checks.chapter_kind("Final Summary") == "final"
    assert checks.chapter_kind("Final 'Big-Idea' Summary") == "final"
    assert checks.chapter_kind("Finally, a new beginning") == "other"
    assert checks.chapter_kind("Final thoughts on habits") == "other"
    assert checks.chapter_kind("Key Idea 3 of 3: Final summary of focus") == "key_idea"


def test_acronym_pattern_allows_lowercase_prefix_and_six_capitals():
    for w in ("fMRI", "NVIDIA", "mRNA", "UNESCO"):
        assert checks.ACRONYM.fullmatch(w), w
    assert not checks.ACRONYM.fullmatch("iPhone")
    assert checks.leftover_english("fMRI mRNA UNESCO NVIDIA").passed


def test_marathi_with_hindi_words_fails_leak_check():
    text = "हे पुस्तक खूप चांगले है और आपण शिकतो. " * 20
    r = checks.leak_words(text, MR)
    assert not r.passed and r.value > 3


def test_clean_marathi_passes_leak_check():
    r = checks.leak_words("हे पुस्तक खूप चांगले आहे आणि आपण यातून शिकतो. " * 20, MR)
    assert r.passed


def test_marathi_using_danda_is_flagged_but_not_hard():
    r = checks.punctuation("हे पुस्तक चांगले आहे। आपण शिकतो। खूप छान।", MR)
    assert not r.passed and not r.hard


def test_length_floor_fails_truncated_chapter():
    en = [{"chapter": "1", "title": "", "content": "x" * 1000}, {"chapter": "2", "title": "", "content": "x" * 1000}]
    tr = [{"chapter": "1", "title": "", "content": "த" * 1200}, {"chapter": "2", "title": "", "content": "த" * 480}]
    ratios = checks.length_ratios(en, tr)
    assert ratios["chapters"] == {"1": 1.2, "2": 0.48}
    by = {r.name: r for r in checks.length_checks(ratios, median=1.2)}
    assert not by["length_floor"].passed and by["length_floor"].hard   # 0.48 < 0.6
    assert not by["length_band"].passed and not by["length_band"].hard


def test_structure_sections_for_free_text():
    good = (f"{TA.format_key_idea(1, 2)}\n{TA_PARA}\n\n{TA.format_key_idea(2, 2)}\n{TA_PARA}\n\n"
            f"{TA.final_heading}\n{TA_PARA}")
    assert checks.structure_sections(good, TA).passed
    skipped = good.replace(TA.format_key_idea(1, 2), "")
    assert not checks.structure_sections(skipped, TA).passed
    empty = f"{TA.format_key_idea(1, 1)}\n\n{TA.final_heading}\n{TA_PARA}"
    assert not checks.structure_sections(empty, TA).passed


def test_to_json_is_serialisable():
    import json
    json.dumps(checks.to_json(checks.run_checks_route_a(EN, _ta_chapters(), TA)), ensure_ascii=False)
