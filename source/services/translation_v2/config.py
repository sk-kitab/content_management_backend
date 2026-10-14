"""Settings for translation v2. Spec: docs/superpowers/specs/2026-10-14-translation-v2-sarvam-design.md"""
from pathlib import Path

ENGINE_VERSION = "tv2-2026-10-14.1"   # bump when a prompt or model changes

DEFAULT_LANGUAGES = ("marathi", "gujarati", "bengali", "odia", "tamil", "telugu", "kannada", "malayalam")
SARVAM_CODES = {
    "english": "en-IN", "hindi": "hi-IN", "marathi": "mr-IN", "gujarati": "gu-IN", "bengali": "bn-IN",
    "odia": "od-IN", "tamil": "ta-IN", "telugu": "te-IN", "kannada": "kn-IN", "malayalam": "ml-IN",
}

SARVAM_URL = "https://api.sarvam.ai/translate"
SARVAM_MODEL = "sarvam-translate:v1"
SARVAM_MAX_CHARS = 2000
SARVAM_USD_PER_10K_CHARS = 0.24      # ₹20 / 10K chars list price; set from the account's plan

EMBED_MODEL = "gemini-embedding-001"

GLOSSARY_MIN = 95.0
DRIFT_MIN = 0.75
_MQM_MIN = {"odia": 93.0}
MQM_DEFAULT = 90.0


def mqm_min(lang: str) -> float:
    return _MQM_MIN.get(lang, MQM_DEFAULT)


CONCURRENCY = {"sarvam": 4, "gemini": 4, "anthropic": 4}

BACKEND = Path(__file__).resolve().parents[3]
GLOSSARY_DIR = Path(__file__).resolve().parent / "glossaries"
WORK_DIR = BACKEND / "tmp" / "translation_v2" / "work"
ENTITY_DIR = BACKEND / "tmp" / "translation_v2" / "entities"

CMS_JOB_MAX_USD = 5.0           # per language job triggered from the CMS
EST_LLM_USD_PER_PAIR = 0.55     # dry-run estimate for Gemini + Opus per book × language
