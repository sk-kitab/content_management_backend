"""Fakes for translation v2 tests. FakeLLM is reused from v1."""
import re

from tests.translation.fakes import FakeLLM  # noqa: F401

LATIN_WORD = re.compile(r"[A-Za-z]+")


def tamilise(text: str, renders: dict[str, str] | None = None) -> str:
    """Fake translation: each entity becomes its render, every other Latin word a Tamil word."""
    renders = renders or {}
    if not renders:
        return LATIN_WORD.sub("சொல்", text)
    pat = re.compile("(" + "|".join(map(re.escape, sorted(renders, key=len, reverse=True))) + ")")
    return "".join(renders[p] if p in renders else LATIN_WORD.sub("சொல்", p) for p in pat.split(text))


class FakeEmbedder:
    def __init__(self, vector=(1.0, 0.0)):
        self.vector = list(vector)
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
        return [self.vector for _ in texts]
