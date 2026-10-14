"""Gemini translation of one chapter: English paragraphs → simple, warm, spoken target language."""
import json

from source.services.translation.languages import LanguageSpec
from source.services.translation.llm import LLMError
from source.services.translation.prompts import translation_system

TEMPERATURE = 0.4
TRANSLATE_RULES = """

**PARAGRAPH MODE:** This replaces the Input/Output format above: the input is
{{glossary, entities, paragraphs:[{{id, english, editable, current}}]}} and the output is
{{"paragraphs": {{"<id>": "<text>"}}}} with exactly the editable ids.
For each paragraph marked "editable": true, translate the English into simple, warm, spoken {name}.
Paragraphs with "editable": false are context only: their "current" is the existing {name} translation (or null);
keep your wording consistent with it and do not return them.
* Use the glossary target term for every glossary concept that appears.
* Write each entity exactly as given in "entities" (keys are English, values are how to write them).
* Keep inline markdown (**bold**, *italic*) where the English has it.
"""


class TranslationError(RuntimeError):
    pass


def _system(spec: LanguageSpec) -> str:
    return translation_system(spec) + TRANSLATE_RULES.format(name=spec.name)


def _truncated(e: LLMError) -> bool:
    return "MAX_TOKENS" in str(e) or "truncated" in str(e)


def _focus(rows: list[dict], ids: list[str], done: dict[str, str]) -> list[dict]:
    """rows with only `ids` editable; every other row is context, with its fresh translation once `done` has it."""
    return [r if r["id"] in ids else {**r, "editable": False, "current": done.get(r["id"], r["current"])}
            for r in rows]


def _attempt(llm, spec: LanguageSpec, rows: list[dict], gslice: dict, renders: dict,
             tag: str) -> dict[str, str] | None:
    """One call for the editable rows. None if the answer is unusable; raises LLMError from the call."""
    ids = [r["id"] for r in rows if r["editable"]]
    prompt = "INPUT:\n" + json.dumps({"glossary": gslice, "entities": renders, "paragraphs": rows}, ensure_ascii=False)
    got = llm.gemini_json(prompt, _system(spec), TEMPERATURE, tag=tag)
    got = got.get("paragraphs") if isinstance(got, dict) else None
    if not isinstance(got, dict) or set(got) != set(ids):
        return None
    if not all(isinstance(got[i], str) and got[i].strip() for i in ids):
        return None
    return {i: got[i].strip() for i in ids}


def _whole(llm, spec: LanguageSpec, rows: list[dict], gslice: dict, renders: dict,
           tag: str) -> dict[str, str] | None:
    """The whole chapter, tried twice; a truncated answer skips the retry (only a split can help)."""
    for _ in range(2):
        try:
            got = _attempt(llm, spec, rows, gslice, renders, tag)
        except LLMError as e:
            if _truncated(e):
                return None
            continue
        if got is not None:
            return got
    return None


def _halves(llm, spec: LanguageSpec, rows: list[dict], ids: list[str], gslice: dict, renders: dict,
            tag: str) -> dict[str, str]:
    """Each half of `ids` once, the other half as context. Raises TranslationError if a half fails."""
    done: dict[str, str] = {}
    half = len(ids) // 2
    for part in (ids[:half], ids[half:]):
        if not part:
            continue
        try:
            got = _attempt(llm, spec, _focus(rows, part, done), gslice, renders, tag)
        except LLMError:
            got = None
        if got is None:
            raise TranslationError(f"Gemini translation failed for {part} ({tag})")
        done.update(got)
    return done


def translate_chapter(llm, spec: LanguageSpec, rows: list[dict], gslice: dict, renders: dict, *,
                      tag: str) -> dict[str, str]:
    """rows: [{"id", "english", "editable", "current"}]. Returns {id: text} for exactly the editable ids.
    Tries the whole chapter (twice), then each half once; raises TranslationError if a half still fails."""
    ids = [r["id"] for r in rows if r["editable"]]
    if not ids:
        return {}
    got = _whole(llm, spec, rows, gslice, renders, tag)
    return got if got is not None else _halves(llm, spec, rows, ids, gslice, renders, tag)
