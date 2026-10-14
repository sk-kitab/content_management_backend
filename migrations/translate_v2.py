#!/usr/bin/env python3
"""
Translation v2 bulk runner: English summaries in Neon → 8 Indian languages via Sarvam + Gemini post-edit,
gated by checks + Opus MQM judge. Spec: docs/superpowers/specs/2026-10-14-translation-v2-sarvam-design.md

Usage (from backend/):
    python -m migrations.translate_v2 --langs all --books 10 --dry-run
    python -m migrations.translate_v2 --langs all --only SUM-533 --max-usd 10        # smoke run
    python -m migrations.translate_v2 --langs all --books 100 --max-usd 200
    python -m migrations.translate_v2 --langs all --stale
"""
import argparse
import asyncio
import sys
from collections import Counter, defaultdict
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from sqlalchemy import select  # noqa: E402

from source.database import SessionLocal  # noqa: E402
from source.models import Summary, Translation  # noqa: E402
from source.services.translation.llm import BudgetExceeded  # noqa: E402
from source.services.translation_v2 import engine, segment, store  # noqa: E402
from source.services.translation_v2.config import (  # noqa: E402
    DEFAULT_LANGUAGES, EST_LLM_USD_PER_PAIR, SARVAM_USD_PER_10K_CHARS)
from source.services.translation_v2.sarvam import SarvamQuotaError  # noqa: E402


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--langs", default="all")
    sel = ap.add_mutually_exclusive_group(required=True)
    sel.add_argument("--books", type=int)
    sel.add_argument("--only")
    sel.add_argument("--stale", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-usd", type=float, default=200.0)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    a.langs = list(DEFAULT_LANGUAGES) if a.langs == "all" else [x.strip() for x in a.langs.split(",") if x.strip()]
    unknown = set(a.langs) - set(DEFAULT_LANGUAGES)
    if unknown:
        ap.error(f"unknown languages: {sorted(unknown)}")
    return a


def _chars(chapters) -> int:
    return sum(len(p.text) for p in segment.segment(chapters) if p.translatable)


async def select_books(s, n: int | None, only: str | None) -> list[tuple[str, int]]:
    q = select(Summary.linear_id, Summary.summary_chapters).where(
        Summary.language == "english", Summary.summary_chapters.is_not(None))
    q = q.where(Summary.linear_id == only) if only else \
        q.order_by(Summary.rating_count.desc(), Summary.average_rating.desc().nulls_last(), Summary.linear_id).limit(n)
    return [(lid, _chars(ch)) for lid, ch in (await s.execute(q)).all()]


async def select_stale(s, langs: list[str], *, write: bool) -> list[tuple[str, str, int]]:
    """(linear_id, lang, translatable chars) for each stale pair. write=True persists the stale marks first
    (store.refresh_stale commits); write=False only reads and never commits or mutates ORM rows."""
    ids = [r for (r,) in (await s.execute(select(Translation.linear_id).distinct()))]
    triples = []
    for lid in ids:
        if write:
            await store.refresh_stale(s, lid)
        en = await store.load_english(s, lid)
        has_en = en is not None and bool(en.summary_chapters)
        h = segment.english_hash(en.summary_chapters) if has_en else None
        chars = _chars(en.summary_chapters) if has_en else 0
        for t in await store.latest_all(s, lid):
            if t.language not in langs:
                continue
            drifted = h is not None and t.status in store.DONE and t.source_hash != h
            if t.status == "stale" or drifted:
                triples.append((lid, t.language, chars))
    return triples


def estimate(books: list[tuple[str, int]], langs: list[str], pairs: list[tuple[str, str]] | None = None) -> dict:
    if pairs is None:
        chars = sum(c for _, c in books)
        n_pairs = len(books) * len(langs)
        sarvam = chars * len(langs) * 2 * 1.1 / 10_000 * SARVAM_USD_PER_10K_CHARS   # forward + back, +10% retries
    else:
        by_lid = dict(books)
        chars = sum(by_lid[lid] for lid, _ in pairs)   # each explicit pair costed once, for its own language
        n_pairs = len(pairs)
        sarvam = chars * 2 * 1.1 / 10_000 * SARVAM_USD_PER_10K_CHARS
    llm = n_pairs * EST_LLM_USD_PER_PAIR
    return {"books": len(books), "pairs": n_pairs, "chars": chars, "sarvam_usd": round(sarvam, 2),
            "llm_usd": round(llm, 2), "total_usd": round(sarvam + llm, 2)}


def _pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else None


def summarize(results) -> str:
    lines = []
    by_lang = defaultdict(list)
    for r in results:
        by_lang[r.lang].append(r)
    for lang, rs in sorted(by_lang.items()):
        c = Counter("skipped" if r.skipped else r.status for r in rs)
        cost = sum(r.cost_usd for r in rs if not r.skipped)
        lines.append(f"{lang:10} " + " ".join(f"{k}={v}" for k, v in sorted(c.items())) + f"  ${cost:.2f}")
    reasons = Counter(r.split(":", 1)[0] for x in results if not x.skipped and x.status == "needs_review"
                      for r in x.reasons)
    if reasons:
        lines.append("top reasons: " + ", ".join(f"{k} ×{v}" for k, v in reasons.most_common(10)))
    lines.append(f"total ${sum(r.cost_usd for r in results if not r.skipped):.2f}")
    return "\n".join(lines)


async def _distributions(pairs) -> str:
    async with SessionLocal() as s:
        mqm, gl = [], []
        for lid, lang in pairs:
            t = await store.latest(s, lid, lang)
            if t and t.scores:
                mqm.append(t.scores.get("mqm"))
                gl.append(t.scores.get("glossary_pct"))
    mqm, gl = [x for x in mqm if x is not None], [x for x in gl if x is not None]
    return (f"MQM p10/p50/p90: {_pct(mqm, .1)}/{_pct(mqm, .5)}/{_pct(mqm, .9)}   "
            f"glossary% p10/p50/p90: {_pct(gl, .1)}/{_pct(gl, .5)}/{_pct(gl, .9)}")


async def _record_unstarted(pairs: set[tuple[str, str]], force: bool) -> set[tuple[str, str]]:
    """Save a "budget" failed row for each pair the stopped run never started, except pairs whose latest
    translation is still current (a failed row is ranked newest by store.latest, so it would shadow it).
    Returns those kept pairs."""
    kept = set()
    async with SessionLocal() as s:
        for lid, lang in sorted(pairs):
            en = await store.load_english(s, lid)
            h = segment.english_hash(en.summary_chapters) if en and en.summary_chapters else ""
            if not force and store.is_current(await store.latest(s, lid, lang), h):
                kept.add((lid, lang))
                continue
            await store.save_failed(s, linear_id=lid, lang=lang, source_hash=h, reason="budget", cost_usd=0.0)
    return kept


async def main(argv) -> int:
    a = parse_args(argv)
    async with SessionLocal() as s:
        if a.stale:
            triples = await select_stale(s, a.langs, write=not a.dry_run)
            books = list(dict((lid, c) for lid, _, c in triples).items())
            pairs = [(lid, lang) for lid, lang, _ in triples]
        else:
            books = await select_books(s, a.books, a.only)
            pairs = [(lid, lang) for lid, _ in books for lang in a.langs]
    if a.dry_run:
        print(f"{len(pairs)} book×language pairs: {[lid for lid, _ in books][:20]}{' …' if len(books) > 20 else ''}")
        print(estimate(books, a.langs, pairs=pairs if a.stale else None))
        return 0

    deps = engine.build_deps(a.max_usd)
    sem = asyncio.Semaphore(a.concurrency)
    stop = asyncio.Event()

    not_started: set[tuple[str, str]] = set()

    async def one(lid, lang):
        async with sem:
            if stop.is_set():
                not_started.add((lid, lang))
                return engine.TranslationResult(lid, lang, "failed", ["not started: run stopped"])
            try:
                r = await engine.run(SessionLocal, deps, lid, lang, force=a.force)
            except BudgetExceeded:
                stop.set()
                return engine.TranslationResult(lid, lang, "failed", ["budget"])
            except SarvamQuotaError as e:
                stop.set()
                return engine.TranslationResult(lid, lang, "failed", [f"sarvam_quota: {e}"])
            except Exception as e:
                return engine.TranslationResult(lid, lang, "failed", [f"error: {e}"])
            print(f"{lid} {lang}: {'skipped ' if r.skipped else ''}{r.status} ${r.cost_usd:.2f} {r.reasons[:3]}",
                  flush=True)
            return r

    results = list(await asyncio.gather(*(one(lid, lang) for lid, lang in pairs)))
    if not_started:
        kept = await _record_unstarted(not_started, a.force)
        for r in results:
            if (r.linear_id, r.lang) in kept:
                r.skipped = True
            elif (r.linear_id, r.lang) in not_started:
                r.reasons = ["budget"]
    print(summarize(results))
    print(await _distributions(pairs))
    failed = any(not r.skipped and r.status == "failed" for r in results)
    return 1 if stop.is_set() or failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
