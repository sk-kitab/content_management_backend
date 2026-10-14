"""Fakes for translation v2 tests. FakeLLM is reused from v1."""
import re

from source.services.translation_v2.mask import TOKEN_RE
from tests.translation.fakes import FakeLLM  # noqa: F401

LATIN_WORD = re.compile(r"[A-Za-z]+")


def tamilise(text: str) -> str:
    """Replace Latin words with a Tamil word, keeping ⟦E…⟧ tokens and the ⟦¶⟧ delimiter intact."""
    parts = re.split(f"({TOKEN_RE.pattern}|⟦¶⟧)", text)
    return "".join(p if TOKEN_RE.fullmatch(p) or p == "⟦¶⟧" else LATIN_WORD.sub("சொல்", p) for p in parts)


class FakeSarvamPost:
    """Callable stand-in for the HTTP post. `script` is a list of (status, body) returned in order;
    once it is exhausted, it answers 200 with `transform(input)`."""

    def __init__(self, script=None, transform=tamilise):
        self.script = list(script or [])
        self.transform = transform
        self.payloads: list[dict] = []

    def __call__(self, payload):
        self.payloads.append(payload)
        if self.script:
            return self.script.pop(0)
        if payload["target_language_code"] == "en-IN":
            return 200, {"translated_text": "back translated text"}
        return 200, {"translated_text": self.transform(payload["input"])}

    def inputs(self, target=None):
        return [p["input"] for p in self.payloads if target is None or p["target_language_code"] == target]


class FakeEmbedder:
    def __init__(self, vector=(1.0, 0.0)):
        self.vector = list(vector)
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
        return [self.vector for _ in texts]
