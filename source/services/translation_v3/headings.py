"""Heading standard for the 8 Indic summaries (docs/summary-heading-guidelines-indic.md): table + validator.

The label wording is PROPOSED and must be confirmed by each native lead (status below). Hindi/English keep
their own rules in docs/summary-heading-guidelines.md."""
import re
from dataclasses import dataclass

from source.services.translation.languages import get as get_spec
from source.services.translation_v3 import guard
from source.services.translation_v3.rulebook import load as load_rulebook

MAX_INTRO_HEADLINE_WORDS = 12
MAX_KEY_TITLE_WORDS = 15


@dataclass(frozen=True)
class Labels:
    intro: str          # followed by "?" and a headline
    key_idea: str       # followed by " N / M: title"
    conclusion: str     # bare word


# status: "proposed" until the native lead signs off (then "approved").
STATUS = "proposed"
LABELS: dict[str, Labels] = {
    "marathi":   Labels("तुम्ही काय शिकाल", "मुख्य विचार", "निष्कर्ष"),
    "gujarati":  Labels("તમે શું શીખશો", "મુખ્ય વિચાર", "નિષ્કર્ષ"),
    "bengali":   Labels("আপনি কী শিখবেন", "মূল ভাবনা", "উপসংহার"),
    "odia":      Labels("ଆପଣ କ'ଣ ଶିଖିବେ", "ମୁଖ୍ୟ ବିଚାର", "ଉପସଂହାର"),
    "tamil":     Labels("நீங்கள் என்ன கற்றுக்கொள்வீர்கள்", "முக்கிய கருத்து", "முடிவுரை"),
    "telugu":    Labels("మీరు ఏమి నేర్చుకుంటారు", "ముఖ్య ఆలోచన", "ముగింపు"),
    "kannada":   Labels("ನೀವು ಏನು ಕಲಿಯುತ್ತೀರಿ", "ಮುಖ್ಯ ವಿಚಾರ", "ಉಪಸಂಹಾರ"),
    "malayalam": Labels("നിങ്ങൾ എന്ത് പഠിക്കും", "പ്രധാന ആശയം", "ഉപസംഹാരം"),
}

# Labels the pilot emitted for the conclusion; retired (see the guide, section 5).
RETIRED_CONCLUSIONS = {l: get_spec(l).final_heading for l in LABELS}


def intro_heading(lang: str, headline: str) -> str:
    return f"### {LABELS[lang].intro}? {headline}"


def key_idea_heading(lang: str, n: int, m: int, title: str) -> str:
    return f"### {LABELS[lang].key_idea} {n} / {m}: {title}"


def conclusion_heading(lang: str) -> str:
    return f"### {LABELS[lang].conclusion}"


def _words(s: str) -> int:
    return len(s.split())


def _text_problems(text: str, lang: str, where: str, rb) -> list[str]:
    spec = get_spec(lang)
    out = []
    if text != text.strip() or "\n" in text:
        out.append(f"{where}: leading/trailing space or line break")
    if "**" in text or "#" in text:
        out.append(f"{where}: markdown or # inside the text")
    if text.rstrip().endswith((".", "।")):
        out.append(f"{where}: full stop or danda at the end")
    if guard.foreign_script_words(text, spec):
        out.append(f"{where}: letters from another script")
    if re.search(r"[A-Za-z]{2,}", text):
        out.append(f"{where}: English letters in the heading")
    if [w for w in rb.ban_words if w in text]:
        out.append(f"{where}: banned word")
    return out


def validate(headings: list[str], lang: str) -> list[str]:
    """headings: the heading line of every chapter, in order, each as stored (starting `### `).
    Returns a list of problems; empty means it follows the standard."""
    lab, spec = LABELS[lang], get_spec(lang)
    rb = load_rulebook(lang, allow_draft=True)
    errs: list[str] = []
    if len(headings) < 3:
        return ["a summary needs an intro, at least one key idea and a conclusion"]
    intro, keys, concl = headings[0], headings[1:-1], headings[-1]

    m = re.fullmatch(rf"### {re.escape(lab.intro)}\? (\S.*)", intro)
    if not m:
        errs.append(f"intro must be '### {lab.intro}? <headline>'; got {intro!r}")
    else:
        if _words(m.group(1)) > MAX_INTRO_HEADLINE_WORDS:
            errs.append(f"intro headline over {MAX_INTRO_HEADLINE_WORDS} words")
        errs += _text_problems(m.group(1), lang, "intro headline", rb)

    pat = re.compile(rf"### {re.escape(lab.key_idea)} (\d+) / (\d+): (\S.*)")
    total = len(keys)
    for i, h in enumerate(keys, 1):
        km = pat.fullmatch(h)
        if not km:
            errs.append(f"key idea {i} must be '### {lab.key_idea} N / M: <title>'; got {h!r}")
            continue
        n, mm, title = int(km.group(1)), int(km.group(2)), km.group(3)
        if n != i:
            errs.append(f"key idea {i} is numbered {n}")
        if mm != total:
            errs.append(f"key idea {i} says M={mm} but the summary has {total} key ideas")
        if _words(title) > MAX_KEY_TITLE_WORDS:
            errs.append(f"key idea {i} title over {MAX_KEY_TITLE_WORDS} words")
        errs += _text_problems(title, lang, f"key idea {i} title", rb)

    if concl != conclusion_heading(lang):
        errs.append(f"conclusion must be exactly '{conclusion_heading(lang)}'; got {concl!r}")
    if RETIRED_CONCLUSIONS[lang] in "\n".join(headings):
        errs.append("a retired conclusion label is still present")
    return errs
