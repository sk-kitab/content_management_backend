"""One targeted fix round for paragraphs the judge or checks flagged."""
import json

from source.services.translation.languages import LanguageSpec
from source.services.translation.llm import LLMError
from source.services.translation.prompts import translation_system

REFINE_RULES = """

**FIX MODE:** This replaces the Input/Output format above: the input is
{{glossary, entities, paragraphs:[{{id, english, current, problems}}]}} and the output is
{{"paragraphs": {{"<id>": "<fixed {name} text>"}}}} for the ids you received.
Each paragraph lists problems found by a reviewer. Rewrite only what the problems require, keeping
everything else. Use the glossary terms and write entities exactly as given.
"""


def refine_chapter(llm, spec: LanguageSpec, rows: list[dict], gslice: dict, renders: dict, *, tag: str) -> dict[str, str]:
    if not rows:
        return {}
    ids = {r["id"] for r in rows}
    prompt = "INPUT:\n" + json.dumps({"glossary": gslice, "entities": renders, "paragraphs": rows}, ensure_ascii=False)
    try:
        got = llm.gemini_json(prompt, translation_system(spec) + REFINE_RULES.format(name=spec.name), 0.3,
                              tag=tag).get("paragraphs") or {}
    except LLMError:
        return {}
    return {i: t.strip() for i, t in got.items() if i in ids and isinstance(t, str) and t.strip()}
