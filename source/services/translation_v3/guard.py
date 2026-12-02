"""Deterministic checks on one translated paragraph: auto-fixes first, then issues that force a rewrite."""
import re
import unicodedata

from source.services.translation.languages import LanguageSpec
from source.services.translation_v3 import config
from source.services.translation_v3.rulebook import Rulebook

# unicodedata names scripts differently from us in one case.
_SCRIPT_TOKEN = {"odia": "ORIYA"}

DOUBLE_END = re.compile(r"([?!][\"'”’)\]*_]*)[.।](?!\.)")
MARKDOWN = re.compile(r"(\*\*|__|\*(?=\S)|(?<=\S)\*|^#{1,6}\s+|^\s*[-•]\s+)", re.M)
BRACKET_LATIN = re.compile(r"\(\s*[A-Za-z][A-Za-z0-9 ,'\-/&.]*\)")
LATIN_WORD = re.compile(r"[A-Za-z]{2,}")
SENTENCE_SPLIT = re.compile(r"(?<=[.।?!])\s+")


def fix(text: str, english: str | None = None) -> str:
    """Safe repairs: ?. -> ?, runs of spaces collapsed, and markdown marks removed unless the English source
    uses them (55 of 84 pilot chapters carry *italic* book titles, which the translation should keep)."""
    t = DOUBLE_END.sub(r"\1", text)
    if not (english and "*" in english):
        t = MARKDOWN.sub("", t)
    return re.sub(r"[ \t]{2,}", " ", t).strip()


def foreign_script_words(text: str, spec: LanguageSpec) -> list[str]:
    """Words holding a letter from another script (Latin excluded: it has its own check).
    The danda is punctuation (category Po) so it never counts, even in Devanagari."""
    want = _SCRIPT_TOKEN.get(spec.key, spec.script.upper())
    bad = []
    for w in re.findall(r"\S+", text):
        for ch in w:
            if unicodedata.category(ch)[0] not in ("L", "M"):
                continue
            name = unicodedata.name(ch, "")
            tok = name.split(" ", 1)[0]
            if tok in (want, "LATIN"):
                continue
            bad.append(w)
            break
    return bad


def issues(text: str, spec: LanguageSpec, rulebook: Rulebook, english: str | None = None) -> list[str]:
    out: list[str] = []
    if foreign := foreign_script_words(text, spec):
        out.append(f"letters from another script in: {', '.join(foreign[:5])}")
    if BRACKET_LATIN.search(text):
        out.append("English words in brackets")
    elif LATIN_WORD.search(text):
        out.append("English words left in the text")
    if "*" in text and not (english and "*" in english):
        out.append("markdown marks that are not in the English")
    if any(w in text for w in spec.leak_words if len(w) > 1):
        hit = [w for w in spec.leak_words if re.search(rf"(?<!\S){re.escape(w)}(?!\S)", text)]
        if hit:
            out.append(f"words from a neighbouring language: {', '.join(hit[:5])}")
    if hit := [w for w in rulebook.ban_words if w in text]:
        out.append(f"banned words: {', '.join(hit[:5])}")
    longest = max((len(s.split()) for s in SENTENCE_SPLIT.split(text) if s.strip()), default=0)
    if longest > config.MAX_SENTENCE_WORDS:
        out.append(f"a sentence of {longest} words (max {config.MAX_SENTENCE_WORDS}): split it")
    return out
