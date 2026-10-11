#!/usr/bin/env python3
"""
Indic translation pilot: translate the most popular English summaries in Neon into Indian languages,
score them, and compare three routes. Spec: docs/superpowers/specs/2026-10-11-indic-translation-pilot-design.md

Neon is read only. Outputs and report go to tmp/exports/indic_pilot/. Re-running resumes.

Usage (from backend/):
    python migrations/indic_pilot.py --dry-run
    python migrations/indic_pilot.py --books 1 --compare-books 0 --langs tamil --routes A --max-usd 5   # smoke test
    python migrations/indic_pilot.py                                               # full pilot
"""
import argparse
import asyncio
import json
import sys
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from sqlalchemy import text  # noqa: E402

from source.database import SessionLocal  # noqa: E402
from source.services.translation import checks, pilot, report, sources  # noqa: E402
from source.services.translation.languages import LANGUAGES, get  # noqa: E402
from source.services.translation.llm import CostMeter, LLM  # noqa: E402

DEFAULT_OUT = BACKEND / "tmp" / "exports" / "indic_pilot"
HINDI_EXPORT = BACKEND / "tmp" / "exports" / "hindi_prod"
BOOKS_DIR = BACKEND / "tmp" / "books"


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--langs", default="tamil,marathi")
    ap.add_argument("--books", type=int, default=10)
    ap.add_argument("--compare-books", type=int, default=3)
    ap.add_argument("--routes", default="A,B,C")
    ap.add_argument("--max-usd", type=float, default=100.0)
    ap.add_argument("--only", help="run a single linear_id")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true")
    return ap.parse_args(argv)


def merge_cost(path: Path, by_route: dict) -> dict:
    total = json.loads(path.read_text()) if path.exists() else {}
    for route, row in by_route.items():
        agg = total.setdefault(route, {k: 0 for k in row})
        for k, v in row.items():
            agg[k] = agg.get(k, 0) + v
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(total, indent=2))
    return total


def describe_chapters(chapters: list[dict]) -> str:
    kinds = Counter(checks.chapter_kind(c["title"]) for c in chapters)
    counts = " ".join(f"{k}={kinds[k]}" for k in ("key_idea", "learn", "final", "other"))
    return f"{len(chapters)} chapters: {counts}"


async def _load(args):
    async with SessionLocal() as s:
        await s.execute(text("SET TRANSACTION READ ONLY"))
        # Extra books are fetched so a comparison book without a PDF can be replaced.
        books = await sources.select_books(s, args.books + args.compare_books, only=args.only)
        hindi = await sources.hindi_reference_ratios(s, HINDI_EXPORT)
    return books, hindi


def main(argv=None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    keys = [k.strip() for k in args.langs.split(",") if k.strip()]
    unknown = [k for k in keys if k not in LANGUAGES]
    if unknown:
        raise SystemExit(f"unknown languages: {unknown}; known: {sorted(LANGUAGES)}")
    langs = [get(k) for k in keys]
    routes = {r.strip().upper() for r in args.routes.split(",") if r.strip()}

    books, hindi = asyncio.run(_load(args))
    if not books:
        raise SystemExit("no English summaries with chapters found")
    print("Books (by Goodreads rating_count):")
    for i, b in enumerate(books[:args.books], 1):
        print(f"  {i:2}. {b.title} — {b.rating_count} ratings ({b.linear_id})")
        if args.dry_run:
            print(f"      {describe_chapters(b.chapters)}")

    if args.dry_run:
        words = {}
        for b in books[:args.compare_books]:
            try:
                words[b.linear_id] = len(sources.fetch_book_text(b, BOOKS_DIR).split())
            except Exception as e:
                print(f"  (no PDF text for {b.title}: {e})")
        est = pilot.estimate_usd(books[:args.books], langs, args.compare_books, routes, words)
        print("Estimated USD:", est, "total", round(sum(est.values()), 2))
        return 0

    store = pilot.Store(args.out)
    meter = CostMeter(max_usd=args.max_usd)
    llm = LLM(meter)
    print(f"Judge: {llm.judge_model}{' (same-model judge)' if llm.same_model_judge else ''}")
    try:
        result = pilot.run_pilot(llm, store, books, langs, args.compare_books, routes,
                                 book_text_fn=lambda b: sources.fetch_book_text(b, BOOKS_DIR),
                                 seed=args.seed, workers=args.workers, part1_n=args.books)
    finally:
        # Persist spend even if the run raises or is interrupted, so cumulative cost stays accurate.
        cost = merge_cost(args.out / "cost.json", meter.by_route())
        cost_by_tag = merge_cost(args.out / "cost_by_tag.json", meter.by_tag)
    medians = pilot.finalize_lengths(store, langs, books)
    rep = report.build_report(store, books, langs, result, medians, hindi, cost,
                              llm.judge_model, llm.same_model_judge,
                              cost_by_tag=cost_by_tag, part1_books=books[:args.books])
    (args.out / "failures.json").write_text(json.dumps(result.failures, ensure_ascii=False, indent=2))
    j, h = report.write_report(store, rep)
    print(f"This run: ${meter.total_usd:.2f}. Report: {h}")
    for f in result.failures:
        print(f"  FAIL {f['step']} {f['lang']} {f['slug']}: {f['error']}")
    if result.budget_hit:
        print("Stopped: --max-usd cap reached. Re-run to continue.")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
