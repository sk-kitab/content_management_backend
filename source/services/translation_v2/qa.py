"""QA for translation v2: deterministic checks, back-translation drift, Opus MQM judge, status gate."""
import re
import unicodedata
from collections import Counter

from source.services.translation import checks as v1
from source.services.translation.checks import CheckResult
from source.services.translation.languages import LanguageSpec

DIGITS = re.compile(r"\d+")


def numbers(text: str) -> list[str]:
    return ["".join(str(unicodedata.digit(c)) for c in m) for m in DIGITS.findall(text)]


def _stray_latin(text: str, allowed: set[str]) -> list[str]:
    return [w for w in v1.LATIN_TOKEN.findall(text)
            if len(re.sub(r"[^A-Za-z]", "", w)) >= 3 and not v1.ACRONYM.fullmatch(w) and w.lower() not in allowed]


def para_failures(src_text: str, final: str, expected_renders: list[str], allowed_latin: set[str]) -> list[str]:
    if not final.strip():
        return ["empty"]
    out = [f"entity:{r}" for r in expected_renders if r not in final]
    if Counter(numbers(src_text)) != Counter(numbers(final)):
        out.append("numbers")
    stray = _stray_latin(final, allowed_latin)
    if stray:
        out.append("english:" + ",".join(sorted(set(stray))))
    return out


def strip_allowed(text: str, allowed_latin: set[str]) -> str:
    return v1.LATIN_TOKEN.sub(lambda m: "" if m.group(0).lower() in allowed_latin else m.group(0), text)


def book_checks(final_text: str, spec: LanguageSpec, allowed_latin: set[str],
                en_ids: list[str], out_ids: list[str]) -> list[CheckResult]:
    cleaned = strip_allowed(final_text, allowed_latin)
    missing = [i for i in en_ids if i not in set(out_ids)]
    return [v1.script_purity(cleaned, spec), v1.leftover_english(cleaned),
            CheckResult("paragraph_ids", en_ids == out_ids, len(missing), 0, missing),
            v1.punctuation(final_text, spec), v1.leak_words(final_text, spec)]


def glossary_adherence(pairs: list[tuple[str, str]], gslice: dict[str, str]) -> float:
    total = hits = 0
    for src, final in pairs:
        for term, target in gslice.items():
            if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", src, re.I):
                total += 1
                hits += target in final
    return 100.0 if total == 0 else round(hits * 100 / total, 2)
