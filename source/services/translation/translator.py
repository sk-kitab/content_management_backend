"""Translate summary chapters (route A) and whole book text (route B)."""
import json
from dataclasses import dataclass, field

from source.services.translation import prompts
from source.services.translation.languages import LanguageSpec


class TranslationError(RuntimeError):
    pass


@dataclass
class ReviewLog:
    applied: list[dict] = field(default_factory=list)
    unapplied: list[dict] = field(default_factory=list)


def _words(s: str) -> int:
    return len(s.split())


def chunk_chapters(chapters: list[dict], max_words: int = 6000) -> list[list[dict]]:
    chunks, cur, n = [], [], 0
    for c in chapters:
        w = _words(c["title"]) + _words(c["content"])
        if cur and n + w > max_words:
            chunks.append(cur)
            cur, n = [], 0
        cur.append(c)
        n += w
    if cur:
        chunks.append(cur)
    return chunks


def chunk_text(text: str, max_words: int = 8000) -> list[str]:
    paras = []
    for p in text.split("\n\n"):
        words = p.split()
        for i in range(0, len(words), max_words):  # a giant paragraph is split by words
            paras.append(" ".join(words[i:i + max_words]))
    chunks, cur, n = [], [], 0
    for p in paras:
        w = _words(p)
        if cur and n + w > max_words:
            chunks.append("\n\n".join(cur))
            cur, n = [], 0
        cur.append(p)
        n += w
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks


def translate_chapters(llm, chapters: list[dict], spec: LanguageSpec, *, tag: str) -> list[dict]:
    system = prompts.translation_system(spec)
    out: list[dict] = []
    for chunk in chunk_chapters(chapters):
        src = [{"chapter": str(c["chapter"]), "title": c["title"], "content": c["content"]} for c in chunk]
        want = [c["chapter"] for c in src]
        for _ in range(2):
            got = llm.gemini_json("Here is the Book\n" + json.dumps(src, ensure_ascii=False), system, 0.5, tag=tag)
            if isinstance(got, list) and [str(c.get("chapter")) for c in got] == want:
                out += [{"chapter": str(c["chapter"]), "title": c.get("title") or "",
                         "content": c.get("content") or ""} for c in got]
                break
        else:
            raise TranslationError(f"chapters {want}: model returned a different chapter list twice")
    return out


def _as_text(chapters: list[dict]) -> str:
    return "\n\n".join(f"## {c['title']}\n{c['content']}" for c in chapters)


def review(llm, english: list[dict], translated: list[dict], spec: LanguageSpec, *,
           tag: str) -> tuple[list[dict], ReviewLog]:
    prompt = (f"**Original English Content (for reference):**\n{_as_text(english)}\n\n"
              f"**{spec.name} Translation to Review:**\n{_as_text(translated)}\n\n"
              f"Review the {spec.name} translation and return ONLY the JSON object.")
    data = llm.gemini_json(prompt, prompts.review_system(spec), 0.3, tag=tag)
    rewrites = data.get("rewrites", []) if isinstance(data, dict) else []
    chapters = [dict(c) for c in translated]
    log = ReviewLog()
    for rw in rewrites:
        old, new = rw.get("original_text") or "", rw.get("rewritten_text") or ""
        hit = False
        if old and new:
            for c in chapters:
                for f in ("title", "content"):
                    if old in c[f]:
                        c[f] = c[f].replace(old, new)
                        hit = True
        (log.applied if hit else log.unapplied).append(rw)
    return chapters, log


def translate_book_text(llm, book_text: str, spec: LanguageSpec, *, tag: str) -> str:
    system = prompts.book_chunk_system(spec)
    return "\n\n".join(
        llm.gemini(f"Translate this part of the book:\n\n{part}", system, 0.5, tag=tag).strip()
        for part in chunk_text(book_text))
