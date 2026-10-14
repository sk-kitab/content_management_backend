"""Sarvam-Translate client: packs paragraphs into ≤2,000-char requests and splits them back."""
import os
import re
import threading
import time
from typing import Callable

import httpx

from source.services.translation.llm import PRICES, CostMeter
from source.services.translation_v2.config import (
    CONCURRENCY, SARVAM_MAX_CHARS, SARVAM_MODEL, SARVAM_URL, SARVAM_USD_PER_10K_CHARS)

# Sarvam bills characters; meter them as "input tokens" at a per-char price.
_PER_M = SARVAM_USD_PER_10K_CHARS * 100
PRICES[SARVAM_MODEL] = {"in": _PER_M, "out": 0.0, "in_long": _PER_M, "out_long": 0.0}

DELIM = "\n⟦¶⟧\n"
ATTEMPTS = 4
SENTENCE = re.compile(r"(?<=[.!?।])\s+")


class SarvamError(RuntimeError):
    pass


class SarvamQuotaError(SarvamError):
    pass


def pack(texts: list[str], limit: int) -> list[list[int]]:
    groups: list[list[int]] = []
    cur: list[int] = []
    size = 0
    for i, t in enumerate(texts):
        add = len(t) + (len(DELIM) if cur else 0)
        if cur and size + add > limit:
            groups.append(cur)
            cur, size, add = [], 0, len(t)
        cur.append(i)
        size += add
    if cur:
        groups.append(cur)
    return groups


def split_long(text: str, limit: int) -> list[str]:
    pieces: list[str] = []
    cur = ""
    for sent in SENTENCE.split(text):
        while len(sent) > limit:                       # one giant sentence: cut on whitespace
            cut = sent.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            if cur:
                pieces.append(cur)
                cur = ""
            pieces.append(sent[:cut].strip())
            sent = sent[cut:].strip()
        if not cur:
            cur = sent
        elif len(cur) + 1 + len(sent) <= limit:
            cur += " " + sent
        else:
            pieces.append(cur)
            cur = sent
    if cur:
        pieces.append(cur)
    return pieces


class SarvamClient:
    def __init__(self, meter: CostMeter, *, api_key: str | None = None,
                 post: Callable[[dict], tuple[int, dict]] | None = None,
                 sleep: Callable[[float], None] = time.sleep, concurrency: int = CONCURRENCY["sarvam"]):
        self.meter = meter
        self.api_key = api_key or os.getenv("SARVAM_API_KEY")
        self._post = post or self._httpx_post
        self._sleep = sleep
        self._sem = threading.Semaphore(concurrency)

    def _httpx_post(self, payload: dict) -> tuple[int, dict]:
        if not self.api_key:
            raise SarvamError("SARVAM_API_KEY is not set")
        r = httpx.post(SARVAM_URL, json=payload, timeout=120,
                       headers={"api-subscription-key": self.api_key})
        try:
            body = r.json()
        except ValueError:
            body = {}
        return r.status_code, body

    def _backoff(self, attempt: int) -> None:
        if attempt < ATTEMPTS - 1:
            self._sleep(2 * 2 ** attempt)

    def _call(self, text: str, source: str, target: str, tag: str) -> str:
        payload = {"input": text, "source_language_code": source, "target_language_code": target,
                   "model": SARVAM_MODEL, "mode": "formal", "numerals_format": "international"}
        last = ""
        for attempt in range(ATTEMPTS):
            self.meter.check()
            start = time.monotonic()
            try:
                with self._sem:
                    status, body = self._post(payload)
            except httpx.TransportError as e:            # connect/read timeouts, resets: retry like a 5xx
                last = f"transport {type(e).__name__}: {e}"
                self._backoff(attempt)
                continue
            if status == 200:
                out = (body or {}).get("translated_text") or ""
                if text.strip() and not out.strip():     # empty answer for non-empty source: retry, never meter
                    last = "200 empty translation"
                    self._backoff(attempt)
                    continue
                self.meter.add(tag, SARVAM_MODEL, len(text), 0, time.monotonic() - start)
                return out
            code = ((body or {}).get("error") or {}).get("code", "")
            last = f"{status} {code}"
            if status == 403 or code == "insufficient_quota_error":
                raise SarvamQuotaError(f"Sarvam quota/auth error: {last}")
            if status == 429 or status >= 500:
                self._backoff(attempt)
                continue
            raise SarvamError(f"Sarvam rejected request: {last}")
        if last == "200 empty translation":
            raise SarvamError(f"Sarvam returned empty translation after {ATTEMPTS} attempts")
        raise SarvamError(f"Sarvam failed after {ATTEMPTS} attempts: {last}")

    def translate(self, texts: list[str], target: str, source: str = "en-IN", *, tag: str) -> list[str]:
        out: list[str] = [""] * len(texts)
        short: list[int] = []
        for i, t in enumerate(texts):
            if not t.strip():
                continue
            if len(t) > SARVAM_MAX_CHARS:
                out[i] = " ".join(self._call(p, source, target, tag) for p in split_long(t, SARVAM_MAX_CHARS))
            else:
                short.append(i)
        for group in pack([texts[i] for i in short], SARVAM_MAX_CHARS):
            idx = [short[j] for j in group]
            if len(idx) == 1:
                out[idx[0]] = self._call(texts[idx[0]], source, target, tag).strip()
                continue
            res = [r.strip() for r in self._call(DELIM.join(texts[i] for i in idx), source, target, tag).split("⟦¶⟧")]
            if len(res) != len(idx):
                for i in idx:
                    out[i] = self._call(texts[i], source, target, tag).strip()
            else:
                for i, r in zip(idx, res):
                    out[i] = r
        return out
