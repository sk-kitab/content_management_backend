"""Free, code-only quality checks on a translated summary. Hard checks gate ship-ready; soft ones flag."""
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any

from source.services.translation.languages import LanguageSpec

MIN_PURITY = 0.97
MAX_LEAKS_PER_1000 = 3
MAX_WRONG_PUNCT = 0.20
PARAGRAPH_TOLERANCE = 0.30
BAND = 0.35
FLOOR = 0.50

LATIN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*")
ACRONYM = re.compile(r"[a-z]?[A-Z][A-Z0-9]{1,5}")
TOKEN_SPLIT = re.compile(r"[\s।.,!?;:\"'“”‘’()\[\]\-—–]+")


@dataclass
class CheckResult:
    name: str
    passed: bool
    value: Any
    threshold: Any
    detail: Any = None
    hard: bool = True


def chapters_text(chapters: list[dict]) -> str:
    return "\n\n".join(f"{c['title']}\n{c['content']}" for c in chapters)


def chapter_kind(title: str) -> str:
    t = title.lower()
    if "key idea" in t:
        return "key_idea"
    if "what you" in t:
        return "learn"
    if re.match(r"\W*final\b[^\n]{0,20}\bsummary", t):
        return "final"
    return "other"


def _paragraphs(text: str) -> int:
    return len([p for p in re.split(r"\n\s*\n", text) if p.strip()])


def script_purity(text: str, spec: LanguageSpec) -> CheckResult:
    letters = [ch for ch in text if unicodedata.category(ch)[0] in "LM"]
    share = sum(spec.in_script(ch) for ch in letters) / max(len(letters), 1)
    stray = Counter(tok for tok in text.split()
                    if any(unicodedata.category(ch)[0] == "L" and not spec.in_script(ch) for ch in tok))
    return CheckResult("script_purity", share >= MIN_PURITY, round(share, 4), MIN_PURITY,
                       stray.most_common(20))


def leftover_english(text: str) -> CheckResult:
    words = Counter(w for w in LATIN_TOKEN.findall(text)
                    if len(re.sub(r"[^A-Za-z]", "", w)) >= 3 and not ACRONYM.fullmatch(w))
    return CheckResult("leftover_english", not words, sum(words.values()), 0, words.most_common(50))


def structure_route_a(english: list[dict], translated: list[dict], spec: LanguageSpec) -> list[CheckResult]:
    problems, flags, headings = [], [], []
    en_nums = [str(c["chapter"]) for c in english]
    tr_nums = [str(c["chapter"]) for c in translated]
    if en_nums != tr_nums:
        problems.append(f"chapters differ: english {en_nums} vs translated {tr_nums}")
    else:
        regex = spec.key_idea_regex()
        for e, t in zip(english, translated):
            n, head = e["chapter"], t["title"] + "\n" + t["content"][:300]
            if not t["content"].strip():
                problems.append(f"ch{n} empty")
            kind = chapter_kind(e["title"])
            if kind == "key_idea" and not regex.search(head):
                headings.append(f"ch{n} key-idea heading missing")
            if kind == "learn" and spec.learn_heading not in head:
                headings.append(f"ch{n} '{spec.learn_heading}' heading missing")
            if kind == "final" and spec.final_heading not in head:
                headings.append(f"ch{n} '{spec.final_heading}' heading missing")
            pe, pt = _paragraphs(e["content"]), _paragraphs(t["content"])
            if pe and abs(pt - pe) / pe > PARAGRAPH_TOLERANCE:
                flags.append(f"ch{n} paragraphs {pt} vs {pe}")
    return [CheckResult("structure", not problems, len(problems), 0, problems),
            CheckResult("headings", not headings, len(headings), 0, headings, hard=False),
            CheckResult("paragraphs", not flags, len(flags), f"±{PARAGRAPH_TOLERANCE:.0%}", flags, hard=False)]


def structure_sections(text: str, spec: LanguageSpec) -> CheckResult:
    """Shape check for routes B and C, which have no English chapter list to match."""
    problems = []
    matches = list(spec.key_idea_regex().finditer(text))
    xs = []
    for m in matches:
        x = int(m["x"])
        if not xs or xs[-1] != x:
            xs.append(x)
    if not xs or xs != list(range(1, len(xs) + 1)):
        problems.append(f"key-idea numbers {xs} are not 1..N")
    final_at = text.find(spec.final_heading)
    if final_at < 0:
        problems.append(f"'{spec.final_heading}' heading missing")
    bounds = [m.end() for m in matches] + ([final_at + len(spec.final_heading)] if final_at >= 0 else [])
    starts = [m.start() for m in matches[1:]] + ([final_at] if final_at >= 0 else []) + [len(text)]
    for i, (a, b) in enumerate(zip(bounds, starts)):
        if len(re.sub(r"\s", "", text[a:b])) < 20:
            problems.append(f"section {i + 1} is empty")
    return CheckResult("structure", not problems, len(problems), 0, problems)


def punctuation(text: str, spec: LanguageSpec) -> CheckResult:
    dandas = text.count("।")
    stops = len(re.findall(r"\.(?=\s|$)", text))
    wrong = stops if spec.sentence_end == "।" else dandas
    share = wrong / max(dandas + stops, 1)
    return CheckResult("punctuation", share <= MAX_WRONG_PUNCT, round(share, 3), MAX_WRONG_PUNCT,
                       {"।": dandas, ".": stops}, hard=False)


def leak_words(text: str, spec: LanguageSpec) -> CheckResult:
    if not spec.leak_words:
        return CheckResult("leak_words", True, 0.0, MAX_LEAKS_PER_1000)
    tokens = [t for t in TOKEN_SPLIT.split(text) if t]
    padded = " " + " ".join(tokens) + " "
    hits = Counter()
    for w in spec.leak_words:
        n = padded.count(f" {w} ")
        if n:
            hits[w] = n
    per_1000 = sum(hits.values()) * 1000 / max(len(tokens), 1)
    return CheckResult("leak_words", per_1000 <= MAX_LEAKS_PER_1000, round(per_1000, 2),
                       MAX_LEAKS_PER_1000, dict(hits))


def length_ratios(english: list[dict], translated: list[dict]) -> dict:
    by = {str(c["chapter"]): len(c["content"]) for c in translated}
    chapters = {str(e["chapter"]): round(by.get(str(e["chapter"]), 0) / max(len(e["content"]), 1), 3)
                for e in english}
    total = sum(by.values()) / max(sum(len(e["content"]) for e in english), 1)
    return {"total": round(total, 3), "chapters": chapters}


def length_checks(ratios: dict, median: float) -> list[CheckResult]:
    out_band = {ch: r for ch, r in ratios["chapters"].items() if abs(r - median) > BAND * median}
    too_short = {ch: r for ch, r in ratios["chapters"].items() if r < FLOOR * median}
    return [CheckResult("length_band", not out_band, len(out_band), f"{median:.2f} ±{BAND:.0%}", out_band, hard=False),
            CheckResult("length_floor", not too_short, len(too_short), f">= {FLOOR * median:.2f}", too_short)]


def run_checks_route_a(english: list[dict], translated: list[dict], spec: LanguageSpec) -> list[CheckResult]:
    text = chapters_text(translated)
    return [script_purity(text, spec), leftover_english(text), *structure_route_a(english, translated, spec),
            punctuation(text, spec), leak_words(text, spec)]


def run_checks_text(text: str, spec: LanguageSpec) -> list[CheckResult]:
    return [script_purity(text, spec), leftover_english(text), structure_sections(text, spec),
            punctuation(text, spec), leak_words(text, spec)]


def checks_passed(results: list[CheckResult]) -> bool:
    return all(r.passed for r in results if r.hard)


def to_json(results: list[CheckResult]) -> list[dict]:
    return [asdict(r) for r in results]
