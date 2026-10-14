"""Gemini post-edit of Sarvam drafts: formal → simple, warm, spoken; glossary and entity enforcement."""
import json

from source.services.translation.languages import LanguageSpec
from source.services.translation.llm import LLMError
from source.services.translation.prompts import translation_system

POSTEDIT_RULES = """

**POST-EDIT MODE:** You receive English paragraphs and a machine draft in {name}. For each paragraph marked
"editable": true, return the improved {name} text. Paragraphs with "editable": false are context only — do not return them.
* Fix only what is needed; keep the draft's correct parts.
* Register: simple, warm, spoken — not textbook. The draft is too formal; make it sound like a friend explaining.
* Use the glossary target term for every glossary concept that appears.
* Write each entity exactly as given in "entities" (keys are English, values are how to write them).
* Keep inline markdown (**bold**, *italic*) where the English has it.
* Return JSON {{"paragraphs": {{"<id>": "<text>"}}}} with exactly the editable ids.
"""


def _system(spec: LanguageSpec) -> str:
    return translation_system(spec) + POSTEDIT_RULES.format(name=spec.name)


def postedit_chapter(llm, spec: LanguageSpec, rows: list[dict], gslice: dict, renders: dict, *, tag: str) -> dict:
    editable = [r["id"] for r in rows if r["editable"]]
    prompt = "INPUT:\n" + json.dumps({"glossary": gslice, "entities": renders, "paragraphs": rows}, ensure_ascii=False)
    for _ in range(2):
        try:
            got = llm.gemini_json(prompt, _system(spec), 0.4, tag=tag).get("paragraphs") or {}
        except LLMError:
            continue
        if set(got) == set(editable) and all(isinstance(got[i], str) and got[i].strip() for i in editable):
            return {"paragraphs": {i: got[i].strip() for i in editable}, "fallback": False}
    return {"paragraphs": {r["id"]: r["draft"] for r in rows if r["editable"]}, "fallback": True}
