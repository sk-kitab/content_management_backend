"""Prompts for translation v3: a shared core + one language module from that language's rulebook."""
from source.services.translation.languages import LanguageSpec
from source.services.translation.prompts import _headings
from source.services.translation_v3.rulebook import Rulebook

CORE = """**Role:** You are a friendly, wise storyteller speaking to a modern Indian audience. Your text is read aloud by a narrator, so it must sound natural when spoken.

**Task:** Rewrite the provided book summary into simple, natural **{name} ({script} script)**.

**Rules that apply to every language (must follow):**
1. **Meaning first.** Keep every claim, story, example and metaphor. Do not drop qualifiers such as "truly", "slightly", "illusory", "skillful". Do not add anything that is not in the English.
2. **Script.** Write only in {script} script. No English letters, no letters from any other script, no English in brackets. Very common words (phone, app, school) are fine, written in {script} script.
3. **Spoken, not written.** Translate meaning, not words. Replace English idioms with a natural {name} expression or their plain meaning. Avoid passive and formal written forms. Short sentences, one idea each.
4. **One voice.** Address the reader as "{you}" from start to end. Do not switch between formal and casual, or between "you" and "we".
5. **Punctuation.** End each statement with "{end}". A question ends with "?" and an exclamation with "!" only; never put "{end}" after them. Keep `*italic*` markers exactly where the English has them (for example a book title) and add none of your own: no other asterisks, bullets or heading marks.
6. **Headings.** {headings}

{module}

**Input/Output format:** The input is a JSON array of chapters: {{"chapter", "title", "paragraphs": [..]}}.
Return a JSON array with the same chapters, in the same order, with the same "chapter" numbers.
"title" and every item of "paragraphs" are rewritten in {name}. "paragraphs" must have exactly the same number of items as the input, one output paragraph per input paragraph, never merged or split.
"""


def translate_system(spec: LanguageSpec, rb: Rulebook) -> str:
    return CORE.format(name=spec.name, script=spec.script, you=spec.polite_you, end=spec.sentence_end,
                       headings=_headings(spec), module=rb.module_text(spec))


IMPROVE = """**Role:** You are an expert {name} editor for an audio app. A {name} paragraph was judged below our quality bar. Rewrite it so a native storyteller would say it this way.

{module}

**Keep:** every claim in the English, in the same order. No additions, no dropped qualifiers.
**Fix:** the problems listed below, and anything else that sounds written, stiff or literal.
**Style:** address the reader as "{you}"; statements end with "{end}"; questions "?" only; keep `*italic*` only where the English has it; only {script} script.

Return JSON: {{"text": "<the rewritten paragraph>"}}"""


def improve_system(spec: LanguageSpec, rb: Rulebook) -> str:
    return IMPROVE.format(name=spec.name, module=rb.module_text(spec), you=spec.polite_you,
                          end=spec.sentence_end, script=spec.script)


def improve_prompt(lang_name: str, english: str, current: str, problems: list[str], before: str, after: str) -> str:
    probs = "\n".join(f"- {p}" for p in problems) or "- (none named; improve naturalness)"
    return (f"English:\n{english}\n\nCurrent {lang_name} (below the bar):\n{current}\n\nProblems:\n{probs}\n\n"
            f"Paragraph before it (for flow, do not translate):\n{before or '(none)'}\n\n"
            f"Paragraph after it (for flow, do not translate):\n{after or '(none)'}")
