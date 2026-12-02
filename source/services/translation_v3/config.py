"""Settings for translation v3: Gemini translates and improves, Opus (through Claude Code) judges.

Plan: docs/translation/v3/PLAN.md
"""
from pathlib import Path

from source.services.translation import llm as v1_llm

ENGINE_VERSION = "tv3-2026-11-15.0"   # bump when a prompt, rulebook format or model changes

DEFAULT_LANGUAGES = ("marathi", "gujarati", "bengali", "odia", "tamil", "telugu", "kannada", "malayalam")

# Translator + improver. Pinned per language: never rely on an alias, because gemini-2.5-pro is rerouted on
# 2026-12-01. Winner of the Nov 2026 bake-off (66 paragraphs, Opus judged) is gemini-4-carbon; change one
# language here only after it wins its own bake-off.
DEFAULT_MODEL = "gemini-4-carbon"
MODEL_BY_LANG: dict[str, str] = {}
FALLBACK_MODEL = "gemini-3.8-flash"


def model_for(lang: str) -> str:
    return MODEL_BY_LANG.get(lang, DEFAULT_MODEL)


# Judge: Opus through `claude -p` (a different model family from the translator, on purpose).
JUDGE_MODEL = "opus"
JUDGE_BATCH = 8
JUDGE_WORKERS = 3
JUDGE_TIMEOUT_S = 600

DIMS = ("accuracy", "spoken_naturalness", "register_consistency")

# "Unacceptable" bar. NEEDS SIGN-OFF. A paragraph with any dimension at or below this is rewritten.
UNACCEPTABLE_MAX = 3
TARGET_MIN = 4           # what we aim for; reported, does not trigger a rewrite on its own
MAX_ROUNDS = 2           # rewrite rounds per paragraph before it goes to the human queue

CHUNK_WORDS = 6000       # words of English per translate call (the batch API allows 32k output tokens, so it uses less)
TRANSLATE_TEMPERATURE = 0.4
IMPROVE_TEMPERATURE = 0.5
MAX_SENTENCE_WORDS = 30  # guard flags sentences longer than this (rulebook can say less)

# USD per 1M tokens, estimates from the Nov 2026 price page; Gemini 4 doubles on 2026-12-01. Verify on billing.
for _m, _p in {
    "gemini-4-carbon": {"in": 2.0, "out": 10.0},
    "gemini-4-argon": {"in": 2.0, "out": 10.0},
    "gemini-3.8-flash": {"in": 0.30, "out": 2.50},
}.items():
    v1_llm.PRICES.setdefault(_m, {**_p, "in_long": _p["in"], "out_long": _p["out"]})

BACKEND = Path(__file__).resolve().parents[3]
RULEBOOK_DIR = Path(__file__).resolve().parent / "rulebooks"
OUT_DIR = BACKEND / "tmp" / "translation_v3"
