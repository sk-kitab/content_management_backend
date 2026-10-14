from source.services.translation_v2.engine import TranslationResult
from migrations import translate_v2 as cli


def test_parse_args_all_langs():
    a = cli.parse_args(["--langs", "all", "--books", "3"])
    assert a.langs == list(cli.DEFAULT_LANGUAGES) and a.books == 3 and a.max_usd == 200.0


def test_parse_args_requires_one_selector():
    import pytest
    with pytest.raises(SystemExit):
        cli.parse_args(["--books", "3", "--only", "SUM-1"])


def test_parse_args_rejects_hindi():
    import pytest
    with pytest.raises(SystemExit):
        cli.parse_args(["--langs", "tamil,hindi", "--books", "3"])


def test_estimate():
    e = cli.estimate([("A", 10_000), ("B", 30_000)], ["tamil", "odia"])
    assert e["pairs"] == 4
    assert e["sarvam_usd"] == round(40_000 * 2 * 2 * 1.1 / 10_000 * cli.SARVAM_USD_PER_10K_CHARS, 2)
    assert e["llm_usd"] == round(4 * cli.EST_LLM_USD_PER_PAIR, 2)


def test_summarize():
    rs = [TranslationResult("A", "tamil", "ready", [], 1, 0.5),
          TranslationResult("B", "tamil", "needs_review", ["mqm<90:80", "glossary<95:90"], 1, 0.7),
          TranslationResult("C", "odia", "failed", ["error: x"], 1, 0.1),
          TranslationResult("D", "odia", "ready", [], 1, 0.0, skipped=True)]
    out = cli.summarize(rs)
    assert "tamil" in out and "ready=1" in out and "needs_review=1" in out and "skipped=1" in out
    assert "mqm<90" in out and "$1.30" in out


# ---- review-fix tests: no live APIs, no Neon writes ----
import asyncio  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402

from source.services.translation.llm import BudgetExceeded  # noqa: E402
from source.services.translation_v2 import engine, segment, store  # noqa: E402

CHAPTERS = {"0": {"title": "### **Heading**", "content": "Some text about sleep."}}


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)


class _NoCommitSession:
    async def execute(self, q):
        return _FakeResult([("SUM-1",)])

    async def commit(self):
        raise AssertionError("dry-run must not commit")


def test_select_stale_read_only_never_commits(monkeypatch):
    h = segment.book_hash(segment.segment(CHAPTERS))

    async def fake_load(s, lid):
        return SimpleNamespace(summary_chapters=CHAPTERS)

    async def fake_latest_all(s, lid):
        return [SimpleNamespace(language="tamil", status="ready", source_hash="old"),
                SimpleNamespace(language="marathi", status="ready", source_hash=h),
                SimpleNamespace(language="bengali", status="stale", source_hash="old"),
                SimpleNamespace(language="odia", status="stale", source_hash="old")]

    def no_refresh(*a, **k):
        raise AssertionError("refresh_stale writes; must not run in dry-run")

    monkeypatch.setattr(store, "load_english", fake_load)
    monkeypatch.setattr(store, "latest_all", fake_latest_all)
    monkeypatch.setattr(store, "refresh_stale", no_refresh)
    out = asyncio.run(cli.select_stale(_NoCommitSession(), ["tamil", "marathi", "bengali"], write=False))
    assert out == [("SUM-1", "tamil", cli._chars(CHAPTERS)), ("SUM-1", "bengali", cli._chars(CHAPTERS))]


class _FakeCtx:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return False


def _patch_main(monkeypatch, books, run_fn, saved):
    async def fake_books(s, n, only):
        return books

    async def fake_load(s, lid):
        return SimpleNamespace(summary_chapters=CHAPTERS)

    async def fake_save_failed(s, *, linear_id, lang, source_hash, reason, cost_usd):
        saved.append({"linear_id": linear_id, "lang": lang, "reason": reason, "cost_usd": cost_usd})

    async def fake_distributions(pairs):
        return "dist"

    monkeypatch.setattr(cli, "SessionLocal", lambda: _FakeCtx())
    monkeypatch.setattr(cli, "select_books", fake_books)
    monkeypatch.setattr(cli, "_distributions", fake_distributions)
    monkeypatch.setattr(cli.engine, "build_deps", lambda max_usd: None)
    monkeypatch.setattr(cli.engine, "run", run_fn)
    monkeypatch.setattr(store, "load_english", fake_load)
    monkeypatch.setattr(store, "save_failed", fake_save_failed)


def test_main_budget_stop_persists_unstarted_pairs(monkeypatch):
    ran, saved, summarized = [], [], []

    async def fake_run(session_factory, deps, lid, lang, *, force=False):
        ran.append(lid)
        raise BudgetExceeded("cap hit")

    h = segment.book_hash(segment.segment(CHAPTERS))

    async def fake_latest(s, lid, lang):
        # B already has a good translation for the current English; C has none.
        if lid == "B":
            return SimpleNamespace(status="ready", source_hash=h)
        return None

    def record_summary(results):
        summarized.extend(results)
        return ""

    _patch_main(monkeypatch, [("A", 100), ("B", 100), ("C", 100)], fake_run, saved)
    monkeypatch.setattr(store, "latest", fake_latest)
    monkeypatch.setattr(cli, "summarize", record_summary)
    code = asyncio.run(cli.main(["--langs", "tamil", "--books", "3", "--concurrency", "1"]))
    assert code == 1
    assert ran == ["A"]
    # B is kept (no shadowing failed row) and reported as skipped; C gets the budget row.
    assert [x["linear_id"] for x in saved] == ["C"]
    assert saved[0]["reason"] == "budget" and saved[0]["cost_usd"] == 0.0 and saved[0]["lang"] == "tamil"
    by_id = {r.linear_id: r for r in summarized}
    assert by_id["B"].skipped is True
    assert by_id["C"].skipped is False and by_id["C"].reasons == ["budget"]
    assert by_id["A"].reasons == ["budget"]


@pytest.mark.parametrize("status,code", [("failed", 1), ("ready", 0)])
def test_main_exit_code_on_failed_results(monkeypatch, status, code):
    async def fake_run(session_factory, deps, lid, lang, *, force=False):
        return engine.TranslationResult(lid, lang, status, ["error: x"] if status == "failed" else [])

    _patch_main(monkeypatch, [("A", 100), ("B", 100)], fake_run, [])
    assert asyncio.run(cli.main(["--langs", "tamil", "--books", "2"])) == code


def test_estimate_pairs_cost_each_pair_once():
    books = [("A", 10_000), ("B", 30_000)]
    e = cli.estimate(books, ["tamil", "odia"], pairs=[("A", "tamil"), ("B", "tamil"), ("B", "odia")])
    assert e["pairs"] == 3
    assert e["sarvam_usd"] == round(70_000 * 2 * 1.1 / 10_000 * cli.SARVAM_USD_PER_10K_CHARS, 2)
    assert e["llm_usd"] == round(3 * cli.EST_LLM_USD_PER_PAIR, 2)


def test_summarize_top_reasons_exclude_failed():
    rs = [engine.TranslationResult("A", "tamil", "needs_review", ["mqm<90:80"]),
          engine.TranslationResult("B", "tamil", "failed", ["budget"])]
    out = cli.summarize(rs)
    top = [ln for ln in out.splitlines() if ln.startswith("top reasons")][0]
    assert "mqm<90" in top and "budget" not in top
