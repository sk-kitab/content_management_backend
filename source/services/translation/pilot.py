"""Pilot orchestration: route A on the top books, routes B and C plus comparison on the top few.

Every step writes one file and is skipped when that file exists, so re-running resumes.
"""
import json
import os
import random
import statistics
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from source.services.summarisation.summary_service import generate_summary
from source.services.translation import checks, judge, translator
from source.services.translation.languages import LanguageSpec
from source.services.translation.llm import BudgetExceeded, cost_usd, GEMINI_MODEL, CLAUDE_JUDGE_MODEL
from source.services.translation.sources import Book, key_ideas


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)

    def path(self, lang: str, slug: str, name: str) -> Path:
        return self.root / lang / slug / name

    def has(self, lang: str, slug: str, name: str) -> bool:
        return self.path(lang, slug, name).exists()

    def read(self, lang: str, slug: str, name: str):
        return json.loads(self.path(lang, slug, name).read_text())

    def read_text(self, lang: str, slug: str, name: str) -> str:
        return self.path(lang, slug, name).read_text()

    def write_text(self, lang: str, slug: str, name: str, text: str) -> None:
        dest = self.path(lang, slug, name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.replace(tmp, dest)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def write(self, lang: str, slug: str, name: str, obj) -> None:
        self.write_text(lang, slug, name, json.dumps(obj, ensure_ascii=False, indent=2))


def chapters_to_md(book: Book, chapters: list[dict]) -> str:
    lines = [f"# {book.title}", f"_{book.author or ''}_", ""]
    for c in chapters:
        lines += [f"## {c['title']}", "", c["content"].strip(), ""]
    return "\n".join(lines)


def route_text(store: Store, lang: str, slug: str, route: str) -> str:
    if route == "A":
        return checks.chapters_text(store.read(lang, slug, "A.json"))
    return store.read(lang, slug, f"{route}.json")["summary"]


def run_route_a(llm, store: Store, book: Book, spec: LanguageSpec) -> None:
    lang, slug = spec.key, book.slug
    if not store.has(lang, slug, "A.json"):
        tr = translator.translate_chapters(llm, book.chapters, spec, tag=f"A:translate:{lang}:{slug}")
        tr, log = translator.review(llm, book.chapters, tr, spec, tag=f"A:review:{lang}:{slug}")
        store.write(lang, slug, "A.review.json", asdict(log))
        store.write_text(lang, slug, "A.md", chapters_to_md(book, tr))
        store.write(lang, slug, "A.json", tr)          # written last: marks the step done
    tr = store.read(lang, slug, "A.json")
    if not store.has(lang, slug, "A.checks.json"):
        store.write(lang, slug, "A.checks.json", {
            "results": checks.to_json(checks.run_checks_route_a(book.chapters, tr, spec)),
            "ratios": checks.length_ratios(book.chapters, tr)})
    if not store.has(lang, slug, "A.scores.json"):
        store.write(lang, slug, "A.scores.json",
                    judge.score_book(llm, book.chapters, tr, spec, tag=f"judge:A:{lang}:{slug}"))


def _summary_route(llm, store, book, spec, route: str, source_text: str) -> None:
    lang, slug = spec.key, book.slug
    if not store.has(lang, slug, f"{route}.json"):
        ideas, summary = generate_summary(source_text, output_language=spec,
                                          call=llm.summary_call(f"{route}:summarise:{lang}:{slug}"))
        store.write_text(lang, slug, f"{route}.md", summary)
        store.write(lang, slug, f"{route}.json", {"key_ideas": ideas, "summary": summary})
    if not store.has(lang, slug, f"{route}.checks.json"):
        text = store.read(lang, slug, f"{route}.json")["summary"]
        store.write(lang, slug, f"{route}.checks.json",
                    {"results": checks.to_json(checks.run_checks_text(text, spec))})


def run_route_b(llm, store: Store, book: Book, spec: LanguageSpec, book_text: str) -> None:
    lang, slug = spec.key, book.slug
    if not store.has(lang, slug, "B.book.txt"):
        store.write_text(lang, slug, "B.book.txt",
                         translator.translate_book_text(llm, book_text, spec, tag=f"B:book:{lang}:{slug}"))
    _summary_route(llm, store, book, spec, "B", store.read_text(lang, slug, "B.book.txt"))


def run_route_c(llm, store: Store, book: Book, spec: LanguageSpec, book_text: str) -> None:
    _summary_route(llm, store, book, spec, "C", book_text)


def run_compare(llm, store: Store, book: Book, spec: LanguageSpec, routes: set[str], seed: int) -> None:
    lang, slug = spec.key, book.slug
    ideas = key_ideas(book.chapters)
    present = sorted(r for r in routes if store.has(lang, slug, f"{r}.json"))
    for r in present:
        text = route_text(store, lang, slug, r)
        if not store.has(lang, slug, f"{r}.free.json"):
            store.write(lang, slug, f"{r}.free.json", judge.score_free(llm, text, spec, tag=f"judge:{r}:{lang}:{slug}"))
        if not store.has(lang, slug, f"{r}.coverage.json"):
            store.write(lang, slug, f"{r}.coverage.json",
                        judge.key_idea_coverage(llm, ideas, text, spec, tag=f"judge:{r}:{lang}:{slug}"))
    done = store.read(lang, slug, "compare.json") if store.has(lang, slug, "compare.json") else {}
    for i, x in enumerate(present):
        for y in present[i + 1:]:
            key = f"{x}-{y}"
            if key in done:
                continue
            rng = random.Random(f"{seed}:{lang}:{slug}:{key}")
            done[key] = judge.compare(llm, ideas, route_text(store, lang, slug, x),
                                      route_text(store, lang, slug, y), spec,
                                      rng=rng, labels=(x, y), tag=f"judge:cmp:{lang}:{slug}")
            store.write(lang, slug, "compare.json", done)


def finalize_lengths(store: Store, langs: list[LanguageSpec], books: list[Book]) -> dict[str, float]:
    medians = {}
    for spec in langs:
        have = [b for b in books if store.has(spec.key, b.slug, "A.checks.json")]
        ratios = [store.read(spec.key, b.slug, "A.checks.json")["ratios"] for b in have]
        if not ratios:
            continue
        median = statistics.median(r["total"] for r in ratios)
        medians[spec.key] = median
        for b, r in zip(have, ratios):
            store.write(spec.key, b.slug, "A.length.json", checks.to_json(checks.length_checks(r, median)))
    return medians


def rerun_reliability(llm, store: Store, langs: list[LanguageSpec], books: list[Book], seed: int, k: int = 3) -> None:
    pool = [(s, b) for s in langs for b in books if store.has(s.key, b.slug, "A.scores.json")]
    for spec, book in random.Random(seed).sample(pool, min(k, len(pool))):
        if not store.has(spec.key, book.slug, "A.scores.rerun.json"):
            tr = store.read(spec.key, book.slug, "A.json")
            store.write(spec.key, book.slug, "A.scores.rerun.json",
                        judge.score_book(llm, book.chapters, tr, spec, tag=f"judge:rerun:{spec.key}:{book.slug}"))


@dataclass
class PilotResult:
    failures: list[dict] = field(default_factory=list)
    budget_hit: bool = False
    swaps: list[dict] = field(default_factory=list)
    compare_books: list[str] = field(default_factory=list)


def _guard(result: PilotResult, step: str, lang: str, slug: str, fn) -> bool:
    if result.budget_hit:
        return False
    try:
        fn()
        return True
    except BudgetExceeded as e:
        result.budget_hit = True
        result.failures.append({"step": step, "lang": lang, "slug": slug, "error": str(e)})
    except Exception as e:  # one bad output never stops the run
        result.failures.append({"step": step, "lang": lang, "slug": slug, "error": f"{type(e).__name__}: {e}",
                                "trace": traceback.format_exc(limit=3)})
    return False


def run_pilot(llm, store: Store, books: list[Book], langs: list[LanguageSpec], compare_n: int,
              routes: set[str], book_text_fn, seed: int = 7, workers: int = 3,
              part1_n: int | None = None) -> PilotResult:
    result = PilotResult()
    part1 = books[:part1_n] if part1_n else books

    # Part 1: route A on every book × language.
    jobs = [(b, s) for b in part1 for s in langs]
    with ThreadPoolExecutor(max(workers, 1)) as pool:
        list(pool.map(lambda job: _guard(result, "A", job[1].key, job[0].slug,
                                         lambda: run_route_a(llm, store, job[0], job[1])), jobs))
    if result.budget_hit:
        return result
    failed_a = {(f["lang"], f["slug"]) for f in result.failures if f["step"] == "A"}

    # Part 2: the top books with a readable PDF, in ranking order; a missing PDF swaps in the next book.
    texts: dict[str, str] = {}
    for b in books:
        if len(texts) >= compare_n or result.budget_hit:
            break
        try:
            texts[b.slug] = book_text_fn(b) if routes & {"B", "C"} else ""
            result.compare_books.append(b.slug)
        except Exception as e:
            result.swaps.append({"skipped": b.slug, "reason": str(e)})
    for b in [b for b in books if b.slug in texts]:
        for s in langs:
            if (s.key, b.slug) not in failed_a:       # a Part 1 failure is not retried (no duplicate paid call)
                _guard(result, "A", s.key, b.slug, lambda: run_route_a(llm, store, b, s))
            if "B" in routes:
                _guard(result, "B", s.key, b.slug, lambda: run_route_b(llm, store, b, s, texts[b.slug]))
            if "C" in routes:
                _guard(result, "C", s.key, b.slug, lambda: run_route_c(llm, store, b, s, texts[b.slug]))
            _guard(result, "compare", s.key, b.slug, lambda: run_compare(llm, store, b, s, routes, seed))

    all_books = part1 + [b for b in books if b.slug in texts and b not in part1]
    finalize_lengths(store, langs, all_books)
    _guard(result, "reliability", "*", "*", lambda: rerun_reliability(llm, store, langs, all_books, seed))
    return result


def estimate_usd(books: list[Book], langs: list[LanguageSpec], compare_n: int, routes: set[str],
                 book_words: dict[str, int]) -> dict[str, float]:
    """Rough cost per route. Assumes 1 English word ≈ 1.35 tokens and Indic output ≈ 3× English tokens."""
    judge_model = CLAUDE_JUDGE_MODEL if os.getenv("ANTHROPIC_API_KEY") else GEMINI_MODEL
    est = {"A": 0.0, "B": 0.0, "C": 0.0, "judge": 0.0}
    for i, b in enumerate(books):
        en = int(sum(len((c["title"] + " " + c["content"]).split()) for c in b.chapters) * 1.35)
        ind = en * 3
        for _ in langs:
            est["A"] += cost_usd(GEMINI_MODEL, en + 3000, ind) + cost_usd(GEMINI_MODEL, en + ind + 3000, en // 3)
            est["judge"] += cost_usd(judge_model, en + ind + 1500 * len(b.chapters), 2000 * len(b.chapters))
            if i < compare_n:
                bk = int(book_words.get(b.linear_id, 80_000) * 1.35)
                if "B" in routes:
                    est["B"] += cost_usd(GEMINI_MODEL, bk, bk * 3) + 2 * cost_usd(GEMINI_MODEL, bk * 3, ind)
                if "C" in routes:
                    est["C"] += 2 * cost_usd(GEMINI_MODEL, bk, ind)
                est["judge"] += 3 * cost_usd(judge_model, en + ind * 2, 3000)
    return {k: round(v, 2) for k, v in est.items()}
