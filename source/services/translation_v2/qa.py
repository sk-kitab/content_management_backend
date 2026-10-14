"""QA for translation v2: deterministic checks, back-translation drift, Opus MQM judge, status gate."""
import json
import re
import unicodedata
from collections import Counter

from source.services.translation import checks as v1
from source.services.translation.checks import CheckResult
from source.services.translation.languages import LanguageSpec
from source.services.translation.llm import LLMError
from source.services.translation_v2.config import DRIFT_MIN, GLOSSARY_MIN, SARVAM_CODES, mqm_min
from source.services.translation_v2.embed import cosine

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


# ── Drift ────────────────────────────────────────────────────────────────────

def drift(sarvam, embedder, lang: str, pairs: dict[str, tuple[str, str]], *, tag: str) -> dict[str, dict]:
    if not pairs:
        return {}
    ids = list(pairs)
    backs = sarvam.translate([pairs[i][1] for i in ids], "en-IN", SARVAM_CODES[lang], tag=tag)
    vecs = embedder.embed([pairs[i][0] for i in ids] + backs)
    n = len(ids)
    return {pid: {"back_translation": backs[k], "drift": round(cosine(vecs[k], vecs[n + k]), 4)}
            for k, pid in enumerate(ids)}


# ── MQM judge ────────────────────────────────────────────────────────────────

CATEGORIES = ("accuracy", "omission", "addition", "terminology", "fluency", "register")
SEVERITIES = ("minor", "major", "critical")
WEIGHTS = {"minor": 1, "major": 5, "critical": 25}

JUDGE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["issues"],
    "properties": {"issues": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["para_id", "category", "severity", "quote", "fix"],
        "properties": {"para_id": {"type": "string"},
                       "category": {"type": "string", "enum": list(CATEGORIES)},
                       "severity": {"type": "string", "enum": list(SEVERITIES)},
                       "quote": {"type": "string"}, "fix": {"type": "string"}}}}},
}

JUDGE_SYSTEM = """You are a strict professional {name} translation reviewer using MQM.
Compare each translation with its English source. Report only real errors, each with the exact quote from the
translation and a corrected {name} fix. Categories: accuracy (meaning changed), omission, addition, terminology
(names/terms inconsistent or wrong), fluency (grammar, unnatural phrasing), register (should be simple, warm,
spoken {name} — not textbook). Severity: minor (reader barely notices), major (meaning or naturalness clearly hurt),
critical (wrong or misleading meaning). Only report issues for paragraph ids listed in judge_ids. If a paragraph has no
errors, report nothing for it."""


def judge_chapter(llm, spec: LanguageSpec, rows: list[dict], judge_ids: list[str], *, tag: str) -> list[dict] | None:
    prompt = "INPUT:\n" + json.dumps({"judge_ids": judge_ids, "paragraphs": rows}, ensure_ascii=False)
    allowed = set(judge_ids)
    for _ in range(2):
        try:
            resp = llm.judge_json(prompt, JUDGE_SYSTEM.format(name=spec.name), JUDGE_SCHEMA, tag=tag)
        except LLMError:
            continue
        return [i for i in resp.get("issues") or []
                if i.get("para_id") in allowed and i.get("category") in CATEGORIES and i.get("severity") in SEVERITIES]
    return None


def mqm_score(issues: list[dict], english_words: int) -> tuple[float, dict]:
    counts = {s: sum(1 for i in issues if i.get("severity") == s) for s in SEVERITIES}
    penalty = sum(WEIGHTS[s] * n for s, n in counts.items()) * 1000 / max(english_words, 1)
    return round(max(0.0, 100 - penalty), 2), counts


# ── Gate ─────────────────────────────────────────────────────────────────────

def gate(lang: str, checks: list[CheckResult], glossary_pct: float, mqm: float, counts: dict,
         drift: dict[str, float | None], unjudged: list[str], extra_reasons: list[str]) -> tuple[str, list[str]]:
    reasons = [f"check:{c.name}" for c in checks if c.hard and not c.passed]
    if glossary_pct < GLOSSARY_MIN:
        reasons.append(f"glossary<{GLOSSARY_MIN:g}:{glossary_pct:g}")
    if counts.get("critical", 0):
        reasons.append(f"critical:{counts['critical']}")
    if mqm < mqm_min(lang):
        reasons.append(f"mqm<{mqm_min(lang):g}:{mqm:g}")
    reasons += [f"drift<{DRIFT_MIN:g}:{pid}" for pid, d in drift.items() if d is not None and d < DRIFT_MIN]
    reasons += [f"unjudged:{ck}" for ck in unjudged]
    reasons += extra_reasons
    return ("ready" if not reasons else "needs_review"), reasons
