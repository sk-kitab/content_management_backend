"""Book entities (names, brands, titles, terms) and how each is written in a target language."""
import hashlib
import json
import os
import re
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from source.services.translation.languages import LanguageSpec
from source.services.translation_v2.config import ENGINE_VERSION
from source.services.translation_v2.glossary import Glossary

TYPES = ("person", "brand", "work_title", "place", "term")
LATIN = re.compile(r"[A-Za-z][A-Za-z0-9'’-]*")

EXTRACT_SYSTEM = (
    "Extract named things from an English book summary so a translator can handle them consistently. "
    "Types: person, brand (products, companies, certifications), work_title (books, films, studies), place, "
    "term (technical or medical words). Copy each text exactly as it appears. Also list up to 15 recurring "
    "abstract concepts (e.g. 'habit loop', 'detachment') as 'concepts'.")
RENDER_SYSTEM = (
    "For each English name or term give: 'translit' = how it is written in {script} script by sound; "
    "'native' = the everyday {name} word for it if one exists, else an empty string.")


@dataclass
class BookEntities:
    title: str
    author: str | None
    entities: list[dict]
    concepts: list[str]

    def texts(self) -> list[str]:
        """Every English text whose rendering must appear in a translation (entities and the title)."""
        return [e["text"] for e in self.entities] + ([self.title] if self.title else [])


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    key = str(Path(path).resolve())
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _cached(path: Path, key: str, compute):
    """Read-compute-write under a per-file lock so parallel languages of one book share one LLM call."""
    with _lock_for(path):
        if path.exists():
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
                if d.get("engine_version") == ENGINE_VERSION and d.get("key") == key:
                    return d["value"]
            except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
                pass    # truncated or foreign file: treat as a miss
        value = compute()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps({"engine_version": ENGINE_VERSION, "key": key, "value": value},
                                  ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return value


def extract(llm, linear_id: str, title: str, author: str | None, english_text: str, cache_dir: Path,
            *, tag: str) -> BookEntities:
    def compute():
        prompt = ('Return JSON {"entities": [{"text", "type"}], "concepts": [str]}.\n\nINPUT:\n' + english_text)
        resp = llm.gemini_json(prompt, EXTRACT_SYSTEM, 0.1, tag=tag)
        if not isinstance(resp, dict):
            resp = {}
        raw_ents = resp.get("entities")
        raw_concepts = resp.get("concepts")
        seen, ents = set(), []
        for e in raw_ents if isinstance(raw_ents, list) else []:
            if not isinstance(e, dict) or not isinstance(e.get("text"), str):
                continue
            t, ty = e["text"].strip(), e.get("type")
            if t and ty in TYPES and t not in seen and t in english_text:
                seen.add(t)
                ents.append({"text": t, "type": ty})
        concepts = [c.strip() for c in raw_concepts if isinstance(c, str) and c.strip()] \
            if isinstance(raw_concepts, list) else []
        return asdict(BookEntities(title, author, ents, concepts))

    key = _digest([title, author, english_text])
    return BookEntities(**_cached(Path(cache_dir) / f"{linear_id}.json", key, compute))


def _apply(rule: str, text: str, item: dict, g: Glossary) -> str:
    translit = (item.get("translit") or "").strip()
    native = (item.get("native") or "").strip()
    if rule == "keep":
        return text
    if rule == "both":
        return f"{text} ({translit})" if translit else text
    if rule == "translate":
        term = g.terms.get(text) or g.terms.get(text.lower())
        return (term or {}).get("target") or native or translit or text
    return translit or text   # transliterate


def renders(llm, ents: BookEntities, spec: LanguageSpec, g: Glossary, cache_dir: Path, linear_id: str,
            *, tag: str) -> dict[str, str]:
    items = [*ents.entities, {"text": ents.title, "type": "book_title"}]
    if ents.author:
        items.append({"text": ents.author, "type": "person"})

    def compute():
        prompt = ('Return JSON {"items": {"<text>": {"translit": str, "native": str}}}.\n\nINPUT:\n'
                  + json.dumps([i["text"] for i in items], ensure_ascii=False))
        return llm.gemini_json(prompt, RENDER_SYSTEM.format(name=spec.name, script=spec.script), 0.2, tag=tag)

    key = _digest(sorted([i["text"], i["type"]] for i in items))
    resp = _cached(Path(cache_dir) / f"{linear_id}.{spec.key}.renders.json", key, compute)
    got = resp.get("items") if isinstance(resp, dict) else None
    if not isinstance(got, dict):
        got = {}
    out = {}
    for i in items:
        text = i["text"]
        override = g.overrides.get(text)
        item = got.get(text)
        if not isinstance(item, dict):
            item = {}
        out[text] = override["render"] if override else _apply(g.rules.get(i["type"], "keep"), text, item, g)
    return out


def latin_words(values) -> set[str]:
    return {w.lower() for v in values for w in LATIN.findall(v)}


def _pattern(texts: list[str]) -> re.Pattern | None:
    ents = sorted({e for e in texts if e and e.strip()}, key=len, reverse=True)
    if not ents:
        return None
    return re.compile(r"(?<!\w)(" + "|".join(map(re.escape, ents)) + r")(?!\w)")


def present(text: str, texts: list[str]) -> list[str]:
    """The entity texts that occur in `text` as whole words, longest first (a longer match hides its parts)."""
    pat = _pattern(texts)
    if pat is None:
        return []
    found = {m.group(1) for m in pat.finditer(text)}
    return sorted(found, key=lambda e: (-len(e), e))
