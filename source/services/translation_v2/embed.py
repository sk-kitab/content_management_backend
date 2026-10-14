"""Gemini multilingual embeddings for the back-translation drift signal."""
import math
import threading
import time

from source.services.translation.llm import LLMError, _default_gemini_factory, _gemini_keys
from source.services.translation_v2.config import CONCURRENCY, EMBED_MODEL

BATCH = 50


def cosine(a, b) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if not na or not nb:
        return 0.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


class GeminiEmbedder:
    def __init__(self, factory=None, sleep=time.sleep):
        self._factory = factory or _default_gemini_factory
        self._sleep = sleep
        self._sem = threading.Semaphore(CONCURRENCY["gemini"])

    def embed(self, texts: list[str]) -> list[list[float]]:
        keys = _gemini_keys()
        if not keys:
            raise LLMError("GOOGLE_GENAI_API_KEY is not set")
        client = self._factory(keys[0])
        out: list[list[float]] = []
        for i in range(0, len(texts), BATCH):
            batch = texts[i:i + BATCH]
            for attempt in range(3):
                try:
                    with self._sem:
                        r = client.models.embed_content(model=EMBED_MODEL, contents=batch)
                    out.extend(list(e.values) for e in r.embeddings)
                    break
                except Exception:
                    if attempt == 2:
                        raise
                    self._sleep(5 * 2 ** attempt)
        return out
