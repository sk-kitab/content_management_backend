"""English summary_chapters → paragraphs with stable IDs and hashes; and back again.

Structural headings ("Key Idea X of Y", "What You'll Take Away?", "Final Summary") are
never machine-translated: they are rendered from LanguageSpec at assembly time.
"""
import hashlib
import re
from dataclasses import dataclass

from source.services.translation.languages import LanguageSpec
from source.services.translation.sources import normalize_chapters

TITLE_RE = re.compile(r"^(?P<open>(?:#{1,6}\s*)?(?:\*\*)?)(?P<body>.*?)(?P<close>(?:\*\*)?)\s*$", re.S)
BLOCK_RE = re.compile(r"^(?P<open>(?:#{1,6}\s+|[-*]\s+|>\s+|\d+\.\s+)?(?:\*\*)?)(?P<body>.*?)(?P<close>(?:\*\*)?)$", re.S)
LABELS = (
    ("key_idea", re.compile(r"^key idea\s+(\d+)\s+of\s+(\d+)\s*[:.\-–—]?\s*", re.I)),
    ("learn", re.compile(r"^what you['’]?ll (?:take away|learn)\s*\?*\s*", re.I)),
    ("final", re.compile(r"^final\b.{0,20}?summary\s*[:.\-–—]?\s*", re.I)),
)
SPLIT = re.compile(r"\n\s*\n")
HAS_LETTER = re.compile(r"[^\W\d_]")


@dataclass(frozen=True)
class Paragraph:
    para_id: str
    chapter_key: str
    kind: str                 # title | body | structural | verbatim
    text: str                 # what gets translated
    prefix: str = ""          # markdown before the text, e.g. "### **"
    suffix: str = ""          # markdown after, e.g. "**"
    label: str | None = None  # "key_idea:1:6" | "learn" | "final"
    label_src: str = ""       # original English label text
    sep: str = ""             # original text between label and text
    source_hash: str = ""

    @property
    def translatable(self) -> bool:
        return self.kind in ("title", "body") and bool(self.text.strip())


def _hash(label: str | None, text: str) -> str:
    norm = re.sub(r"\s+", " ", text.strip())
    return hashlib.sha256(f"{label or ''}|{norm}".encode()).hexdigest()


def _wrap(regex: re.Pattern, s: str) -> tuple[str, str, str]:
    m = regex.match(s)
    open_, body, close = m["open"], m["body"], m["close"]
    if open_.endswith("**") != (close == "**"):   # "**Bold** rest" is inline bold, not a wrapper
        if open_.endswith("**"):
            open_, body = open_[:-2], "**" + body
        else:
            body, close = body + close, ""
    return open_, body, close


def _title(key: str, title: str) -> Paragraph:
    open_, body, close = _wrap(TITLE_RE, title.strip())
    label = label_src = sep = None
    text = body
    for name, rx in LABELS:
        m = rx.match(body)
        if m:
            part = m.group(0)
            label_src = part.rstrip(" :.-–—")
            sep = part[len(label_src):]
            label = name if name != "key_idea" else f"key_idea:{m.group(1)}:{m.group(2)}"
            text = body[m.end():]
            break
    kind = "title" if text.strip() else ("structural" if label else "verbatim")
    return Paragraph(f"c{key}.p0", key, kind, text, open_, close, label, label_src or "", sep or "",
                     _hash(label, text))


def _body(key: str, n: int, block: str) -> Paragraph:
    open_, body, close = _wrap(BLOCK_RE, block)
    kind = "body" if HAS_LETTER.search(body) else "verbatim"
    return Paragraph(f"c{key}.p{n}", key, kind, body, open_, close, source_hash=_hash(None, block))


def _chapters(raw) -> list[dict]:
    """The usual shape is {"0": {"title", "content"}, ...}. v1 normalize_chapters drops a whole book when any
    chapter has empty content (e.g. a title-only Final chapter), so use it only for other shapes."""
    if isinstance(raw, dict) and raw and all(isinstance(v, dict) for v in raw.values()):
        keys = sorted(raw, key=lambda k: (0, int(k), "") if str(k).isdigit() else (1, 0, str(k)))
        return [{"chapter": str(k), "title": raw[k].get("title") or "", "content": raw[k].get("content") or ""}
                for k in keys]
    return normalize_chapters(raw)


def segment(raw_chapters) -> list[Paragraph]:
    out: list[Paragraph] = []
    for ch in _chapters(raw_chapters):
        key = str(ch["chapter"])
        out.append(_title(key, ch.get("title") or ""))
        blocks = [b.strip() for b in SPLIT.split(ch.get("content") or "") if b.strip()]
        out.extend(_body(key, i + 1, b) for i, b in enumerate(blocks))
    return out


def book_hash(paras: list[Paragraph]) -> str:
    return hashlib.sha256("\n".join(f"{p.para_id}:{p.source_hash}" for p in paras).encode()).hexdigest()


def english_hash(raw_chapters) -> str:
    """book_hash of English summary_chapters: what a translation's source_hash is compared with."""
    return book_hash(segment(raw_chapters))


def _label_text(p: Paragraph, spec: LanguageSpec | None) -> str:
    if spec is None or not p.label:
        return p.label_src
    if p.label.startswith("key_idea:"):
        _, x, y = p.label.split(":")
        return spec.format_key_idea(x, y)
    return spec.learn_heading if p.label == "learn" else spec.final_heading


def _render(p: Paragraph, text: str, spec: LanguageSpec | None) -> str:
    if p.kind == "verbatim" and not p.label:
        return p.prefix + p.text + p.suffix
    label = _label_text(p, spec)
    if not label:
        core = text
    elif spec is None:
        core = label + p.sep + text
    else:
        core = label + (": " + text if text.strip() else "")
    return p.prefix + core + p.suffix


def assemble(paras: list[Paragraph], finals: dict[str, str], spec: LanguageSpec | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for p in paras:
        text = finals.get(p.para_id, "") if p.translatable else p.text
        rendered = _render(p, text, spec)
        ch = out.setdefault(p.chapter_key, {"title": "", "content": ""})
        if p.para_id.endswith(".p0"):
            ch["title"] = rendered
        else:
            ch["content"] = rendered if not ch["content"] else ch["content"] + "\n\n" + rendered
    return out


def to_markdown(chapters: dict) -> str:
    keys = sorted(chapters, key=lambda k: int(k) if str(k).isdigit() else 0)
    return "\n\n".join(f"{chapters[k]['title']}\n\n{chapters[k]['content']}".strip() for k in keys)
