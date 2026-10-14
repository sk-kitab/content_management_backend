"""Per-language term base in glossaries/<lang>.yaml. Gemini drafts missing terms (source: auto);
entries a person has edited (source: human) are never overwritten."""
import fcntl
import json
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from source.services.translation.languages import LanguageSpec

DEFAULT_RULES = {"book_title": "both", "work_title": "both", "person": "transliterate",
                 "place": "transliterate", "brand": "keep", "term": "translate"}

_thread_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


@dataclass
class Glossary:
    lang: str
    rules: dict = field(default_factory=lambda: dict(DEFAULT_RULES))
    terms: dict = field(default_factory=dict)       # english → {"target", "source", "added"}
    overrides: dict = field(default_factory=dict)   # entity text → {"render"}


def _path(lang: str, root: Path) -> Path:
    return Path(root) / f"{lang}.yaml"


def load(lang: str, root: Path) -> Glossary:
    p = _path(lang, root)
    if not p.exists():
        return Glossary(lang)
    d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return Glossary(lang, {**DEFAULT_RULES, **(d.get("rules") or {})}, d.get("terms") or {}, d.get("overrides") or {})


def save(g: Glossary, root: Path) -> None:
    p = _path(g.lang, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".yaml.tmp")
    tmp.write_text(yaml.safe_dump({"rules": g.rules, "terms": g.terms, "overrides": g.overrides},
                                  allow_unicode=True, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


@contextmanager
def _locked(lang: str, root: Path):
    with _guard:
        tl = _thread_locks.setdefault(f"{root}:{lang}", threading.Lock())
    Path(root).mkdir(parents=True, exist_ok=True)
    with tl, open(Path(root) / f".{lang}.lock", "w") as fh:   # threads in this process, then other processes
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


SYSTEM = ("You build a translation glossary for a book-summary app. For each English concept give the single "
          "best {name} ({script} script) term a native reader would understand: everyday words over Sanskritised "
          "textbook words; keep a widely used English loanword (in {script} script) when that is what people say.")


def ensure(llm, spec: LanguageSpec, concepts: list[str], root: Path, *, tag: str) -> Glossary:
    with _locked(spec.key, root):
        g = load(spec.key, root)
        known = {k.lower() for k in g.terms}
        missing = sorted({c.strip() for c in concepts if c.strip() and c.strip().lower() not in known})
        if missing:
            prompt = ('Return JSON {"terms": {"<concept>": "<target term>"}} for every concept.\n\nINPUT:\n'
                      + json.dumps(missing, ensure_ascii=False))
            resp = llm.gemini_json(prompt, SYSTEM.format(name=spec.name, script=spec.script), 0.2, tag=tag)
            got = {k.lower(): v for k, v in (resp.get("terms") or {}).items() if isinstance(v, str) and v.strip()}
            for c in missing:
                if c.lower() in got:
                    g.terms[c] = {"target": got[c.lower()].strip(), "source": "auto", "added": date.today().isoformat()}
            save(g, root)
        return g


def slice_for(g: Glossary, english_text: str) -> dict[str, str]:
    return {term: e["target"] for term, e in g.terms.items()
            if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", english_text, re.I)}
