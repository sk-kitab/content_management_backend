from source.services.translation_v2.engine import TranslationResult
from migrations import translate_v2 as cli


def test_parse_args_all_langs():
    a = cli.parse_args(["--langs", "all", "--books", "3"])
    assert a.langs == list(cli.DEFAULT_LANGUAGES) and a.books == 3 and a.max_usd == 200.0


def test_parse_args_requires_one_selector():
    import pytest
    with pytest.raises(SystemExit):
        cli.parse_args(["--books", "3", "--only", "SUM-1"])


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
