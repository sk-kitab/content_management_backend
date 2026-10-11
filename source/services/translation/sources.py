"""Read-only access to Neon English summaries and their source PDFs for the translation pilot."""
import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from source.models import Summary


@dataclass
class Book:
    linear_id: str
    title: str
    author: str | None
    slug: str
    rating_count: int
    average_rating: float | None
    pdf_path: str | None
    chapters: list[dict]


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def normalize_chapters(raw) -> list[dict]:
    """Return [{"chapter": "1", "title", "content"}] sorted by chapter, or [] if unusable."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    if isinstance(raw, dict):
        for key in ("chapters", "summary_chapters"):
            if isinstance(raw.get(key), list):
                raw = raw[key]
                break
    if isinstance(raw, dict):
        items = []
        for i, (k, v) in enumerate(raw.items()):
            if isinstance(v, dict):
                items.append({"chapter": v.get("chapter", k), "title": v.get("title", ""),
                              "content": v.get("content", "")})
            elif str(k).isdigit():
                items.append({"chapter": k, "title": "", "content": str(v)})
            else:
                items.append({"chapter": i + 1, "title": k, "content": str(v)})
        raw = items
    if not isinstance(raw, list):
        return []
    out = []
    for i, c in enumerate(raw):
        if not isinstance(c, dict):
            continue
        out.append({"chapter": str(c.get("chapter", c.get("chapter_number", i + 1))),
                    "title": c.get("title") or c.get("chapter_title") or "",
                    "content": c.get("content") or c.get("text") or ""})
    if all(c["chapter"].isdigit() for c in out):
        out.sort(key=lambda c: int(c["chapter"]))
    if not out or any(not c["content"].strip() for c in out):
        return []
    return out


def key_ideas(chapters: list[dict]) -> list[dict]:
    found = [c for c in chapters if "key idea" in c["title"].lower()]
    return found or chapters[1:-1]


async def select_books(session, n: int, only: str | None = None) -> list[Book]:
    q = select(Summary).where(Summary.language == "english")
    if only:
        q = q.where(Summary.linear_id == only)
    q = q.order_by(Summary.rating_count.desc().nullslast(), Summary.average_rating.desc().nullslast(),
                   Summary.linear_id)
    books = []
    for s in (await session.execute(q)).scalars():
        chapters = normalize_chapters(s.summary_chapters)
        if not chapters:
            continue
        books.append(Book(s.linear_id, s.title, s.author, slugify(s.title), s.rating_count or 0,
                          s.average_rating, s.pdf_supabase_path, chapters))
        if len(books) == n:
            break
    return books


def fetch_book_text(book: Book, books_dir: Path) -> str:
    from source.routers.summarisation import _extract_text, _fetch_pdf
    if not book.pdf_path:
        raise FileNotFoundError(f"{book.linear_id} has no pdf_supabase_path")
    dest = books_dir / f"{book.linear_id}.pdf"
    if not dest.exists():
        books_dir.mkdir(parents=True, exist_ok=True)
        asyncio.run(_fetch_pdf(book.pdf_path, str(dest)))
    text = _extract_text(str(dest))
    if len(text.split()) < 2000:
        raise ValueError(f"{book.linear_id}: extracted only {len(text.split())} words from the PDF")
    return text


async def hindi_reference_ratios(session, export_dir: Path) -> list[float]:
    """Hindi/English length ratio for exported Hindi books that match a Neon English title."""
    files = sorted(export_dir.glob("*.json"))
    if not files:
        return []
    rows = (await session.execute(select(Summary.title, Summary.summary_chapters)
                                  .where(Summary.language == "english"))).all()
    english = {_norm_title(t): normalize_chapters(ch) for t, ch in rows}
    ratios = []
    for f in files:
        rec = json.loads(f.read_text())
        en = english.get(_norm_title(rec.get("title", "")))
        if en:
            hi_len = sum(len(c.get("content") or "") for c in rec.get("chapters", []))
            ratios.append(round(hi_len / max(sum(len(c["content"]) for c in en), 1), 3))
    return ratios
