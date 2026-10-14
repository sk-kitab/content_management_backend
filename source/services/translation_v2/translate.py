"""Gemini translation of one chapter: English paragraphs → simple, warm, spoken target language."""
import json

from source.services.translation.languages import LanguageSpec
from source.services.translation.llm import LLMError
from source.services.translation.prompts import translation_system

TEMPERATURE = 0.4
TRANSLATE_RULES = """

**PARAGRAPH MODE:** You receive English paragraphs keyed by id. For each paragraph marked "editable": true,
translate the English into simple, warm, spoken {name}. Paragraphs with "editable": false are context only: their
"current" is the existing {name} translation; keep your wording consistent with it and do not return them.
* Use the glossary target term for every glossary concept that appears.
* Write each entity exactly as given in "entities" (keys are English, values are how to write them).
* Keep inline markdown (**bold**, *italic*) where the English has it.
* Return JSON {{"paragraphs": {{"<id>": "<text>"}}}} with exactly the editable ids.
"""


class TranslationError(RuntimeError):
    pass


def _system(spec: LanguageSpec) -> str:
    return translation_system(spec) + TRANSLATE_RULES.format(name=spec.name)


def _attempt(llm, spec: LanguageSpec, rows: list[dict], ids: list[str], gslice: dict, renders: dict,
             tag: str) -> dict[str, str] | None:
    """One call translating `ids` (other editable rows left out, context rows kept). None if the answer is unusable."""
    sent = [r for r in rows if not r["editable"] or r["id"] in ids]
    prompt = "INPUT:\n" + json.dumps({"glossary": gslice, "entities": renders, "paragraphs": sent}, ensure_ascii=False)
    try:
        got = llm.gemini_json(prompt, _system(spec), TEMPERATURE, tag=tag)
    except LLMError:
        return None
    got = got.get("paragraphs") if isinstance(got, dict) else None
    if not isinstance(got, dict) or set(got) != set(ids):
        return None
    if not all(isinstance(got[i], str) and got[i].strip() for i in ids):
        return None
    return {i: got[i].strip() for i in ids}


def translate_chapter(llm, spec: LanguageSpec, rows: list[dict], gslice: dict, renders: dict, *,
                      tag: str) -> dict[str, str]:
    """rows: [{"id", "english", "editable", "current"}]. Returns {id: text} for exactly the editable ids.
    Tries the whole chapter twice, then each half once; raises TranslationError if a half still fails."""
    ids = [r["id"] for r in rows if r["editable"]]
    if not ids:
        return {}
    for _ in range(2):
        got = _attempt(llm, spec, rows, ids, gslice, renders, tag)
        if got is not None:
            return got
    out: dict[str, str] = {}
    half = len(ids) // 2
    for part in (ids[:half], ids[half:]):
        if not part:
            continue
        got = _attempt(llm, spec, rows, part, gslice, renders, tag)
        if got is None:
            raise TranslationError(f"Gemini translation failed for {part} ({tag})")
        out.update(got)
    return out
