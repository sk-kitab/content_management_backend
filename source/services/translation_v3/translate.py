"""Chapter translation with Gemini. One call per chunk of chapters; paragraph count must survive."""
import json

from source.services.translation.languages import LanguageSpec
from source.services.translation.llm import LLM, LLMError
from source.services.translation.translator import chunk_chapters
from source.services.translation_v3 import config, guard
from source.services.translation_v3.prompt import translate_system
from source.services.translation_v3.rulebook import Rulebook


class TranslationError(RuntimeError):
    pass


def split_paragraphs(content: str) -> list[str]:
    import re
    return [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]


def translate_chapters(llm: LLM, chapters: list[dict], spec: LanguageSpec, rb: Rulebook, *,
                       model: str, tag: str) -> list[dict]:
    """chapters: [{chapter, title, content}] -> [{chapter, title, paragraphs}] (paragraphs already guard.fix'ed)."""
    system = translate_system(spec, rb)
    src_all = [{"chapter": str(c["chapter"]), "title": c["title"], "paragraphs": split_paragraphs(c["content"])}
               for c in chapters]
    by_ch = {c["chapter"]: c for c in src_all}
    out: list[dict] = []
    chunks = chunk_chapters([{**c, "content": "\n\n".join(c["paragraphs"])} for c in src_all], config.CHUNK_WORDS)
    if hasattr(llm, "prefetch"):      # batch runner: queue every chunk's first attempt at once
        llm.prefetch([("Here is the Book\n" + json.dumps([by_ch[str(c["chapter"])] for c in ch], ensure_ascii=False),
                       system, config.TRANSLATE_TEMPERATURE, model) for ch in chunks])
    for chunk in chunks:
        src = [by_ch[str(c["chapter"])] for c in chunk]
        want = {c["chapter"]: len(c["paragraphs"]) for c in src}
        prompt = "Here is the Book\n" + json.dumps(src, ensure_ascii=False)
        problem = ""
        for attempt in range(2):
            try:
                got = llm.gemini_json(prompt + problem, system, config.TRANSLATE_TEMPERATURE, tag=tag, model=model)
            except LLMError as e:
                problem = f"\n\nPrevious attempt failed ({e}). Return valid JSON only."
                continue
            ok = (isinstance(got, list) and [str(c.get("chapter")) for c in got] == list(want)
                  and all(isinstance(c.get("paragraphs"), list) and len(c["paragraphs"]) == want[str(c["chapter"])]
                          for c in got))
            if ok:
                out += [{"chapter": str(c["chapter"]), "title": guard.fix(c.get("title") or ""),
                         "paragraphs": [guard.fix(str(p), by_ch[str(c["chapter"])]["paragraphs"][i])
                                for i, p in enumerate(c["paragraphs"])]} for c in got]
                break
            problem = ("\n\nYour previous answer had the wrong chapters or a different number of paragraphs. "
                       "Return the same chapters in the same order; each chapter's \"paragraphs\" must have "
                       "exactly the same number of items as the input.")
        else:
            raise TranslationError(f"chapters {list(want)}: wrong chapter list or paragraph count twice")
    return out
