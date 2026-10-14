"""Settings for translation v2. Architecture: https://claude.ai/code/artifact/114602c9-5664-4704-9d64-cacca7d14650"""
from pathlib import Path

ENGINE_VERSION = "tv2-2026-10-14.2"   # bump when a prompt or model changes

DEFAULT_LANGUAGES = ("marathi", "gujarati", "bengali", "odia", "tamil", "telugu", "kannada", "malayalam")

BACKTRANSLATE_MODEL = "gemini-2.5-flash"   # drift back-translation; translation and refine use v1 GEMINI_MODEL
EMBED_MODEL = "gemini-embedding-001"

GLOSSARY_MIN = 95.0
DRIFT_MIN = 0.75
_MQM_MIN = {"odia": 93.0}
MQM_DEFAULT = 90.0


def mqm_min(lang: str) -> float:
    return _MQM_MIN.get(lang, MQM_DEFAULT)


CONCURRENCY = {"gemini": 4, "anthropic": 4}

BACKEND = Path(__file__).resolve().parents[3]
GLOSSARY_DIR = Path(__file__).resolve().parent / "glossaries"
WORK_DIR = BACKEND / "tmp" / "translation_v2" / "work"
ENTITY_DIR = BACKEND / "tmp" / "translation_v2" / "entities"

CMS_JOB_MAX_USD = 5.0           # per language job triggered from the CMS
# Dry-run estimate per book × language, from the v1 prod pilot (81 pairs, tmp/exports/indic_pilot_prod):
#   Gemini 2.5 Pro translate: pilot 1 Route A translate+review was $2.09 / 8 pairs = $0.26, of which translate
#     $0.12; the prod pilot's translate spent $0.095/pair (~9K output tokens incl. thinking, $10/M).
#     v2 sends ~9 chapter calls, each repeating the ~2.5K-token system + glossary + entities
#     (~22K input, $1.25/M) → ~$0.14.
#   Gemini 2.5 Pro refine: about half the chapters, ~5K output tokens → ~$0.06.
#   Gemini 2.5 Flash back-translation: ~10K input ($0.30/M) + ~8K output incl. thinking ($2.50/M) → ~$0.03.
#   Opus judge: v1 averaged $0.044/call (judge $32.41 / 745 calls; pilot 1: $4.56 / 93 = $0.049); v2 makes ~9
#     chapter calls + ~4 re-judges after refine → ~13 × $0.044 ≈ $0.57.
#   Entities / glossary / renders share: ~$0.02.
#   Total ≈ $0.82; rounded up for retries.
EST_LLM_USD_PER_PAIR = 0.85
