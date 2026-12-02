"""One entry point for every model call in the translation pilot, with token and cost accounting.

Gemini does translation, review and summarisation. The judge is Claude when ANTHROPIC_API_KEY is
set (a different model family grades less generously), else Gemini at temperature 0.
"""
import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

GEMINI_MODEL = "gemini-2.5-pro"
GEMINI_FLASH_MODEL = "gemini-2.5-flash"
CLAUDE_JUDGE_MODEL = "claude-opus-5-5"
LONG_PROMPT_TOKENS = 200_000

# USD per 1M tokens. Gemini 2.5 Pro bills prompts over 200k tokens at the long-context rate.
PRICES = {
    GEMINI_MODEL: {"in": 1.25, "out": 10.0, "in_long": 2.50, "out_long": 15.0},
    # Flash has one rate at every prompt length (list price, paid tier; verify against the account's billing).
    GEMINI_FLASH_MODEL: {"in": 0.30, "out": 2.50, "in_long": 0.30, "out_long": 2.50},
    CLAUDE_JUDGE_MODEL: {"in": 4.0, "out": 20.0, "in_long": 4.0, "out_long": 20.0},
}
JSON_RETRY_SUFFIX = "\n\nReturn valid JSON only."


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    p = PRICES.get(model, PRICES[CLAUDE_JUDGE_MODEL] if model.startswith("claude") else PRICES[GEMINI_MODEL])
    long = input_tokens > LONG_PROMPT_TOKENS
    return (input_tokens * p["in_long" if long else "in"]
            + output_tokens * p["out_long" if long else "out"]) / 1e6


@dataclass
class CostMeter:
    max_usd: float = float("inf")
    discount: float = 1.0      # 0.5 for Gemini batch API calls
    by_tag: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def total_usd(self) -> float:
        with self._lock:
            return sum(row["usd"] for row in self.by_tag.values())

    def check(self) -> None:
        if self.total_usd >= self.max_usd:
            raise BudgetExceeded(f"spent ${self.total_usd:.2f} of ${self.max_usd:.2f} cap")

    def add(self, tag: str, model: str, input_tokens: int, output_tokens: int, seconds: float) -> None:
        with self._lock:
            row = self.by_tag.setdefault(
                tag, {"input_tokens": 0, "output_tokens": 0, "usd": 0.0, "seconds": 0.0, "calls": 0})
            row["input_tokens"] += input_tokens
            row["output_tokens"] += output_tokens
            row["usd"] += cost_usd(model, input_tokens, output_tokens) * self.discount
            row["seconds"] += seconds
            row["calls"] += 1

    def by_route(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        with self._lock:
            for tag, row in self.by_tag.items():
                agg = out.setdefault(tag.split(":", 1)[0],
                                     {"input_tokens": 0, "output_tokens": 0, "usd": 0.0, "seconds": 0.0, "calls": 0})
                for k in agg:
                    agg[k] += row[k]
        return out


def _gemini_keys() -> list[str]:
    primary = (os.getenv("GOOGLE_GENAI_API_KEY") or os.getenv("GOOGLE_API_KEY")
               or os.getenv("GEMINI_API_KEY"))
    return [k for k in (primary, os.getenv("GOOGLE_GENAI_API_KEY1")) if k]


def _default_gemini_factory(api_key: str):
    from google import genai
    from google.genai import types
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=600_000))


def _default_claude_factory():
    import anthropic
    return anthropic.Anthropic()


def _finish_name(r) -> str | None:
    cands = getattr(r, "candidates", None)
    if not cands:
        return None
    fr = cands[0].finish_reason
    return None if fr is None else getattr(fr, "name", str(fr))


class LLM:
    def __init__(self, meter: CostMeter, judge_model: str | None = None,
                 gemini_factory: Callable | None = None, claude_factory: Callable | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.meter = meter
        self.judge_model = judge_model or (
            CLAUDE_JUDGE_MODEL if os.getenv("ANTHROPIC_API_KEY") else GEMINI_MODEL)
        self.same_model_judge = self.judge_model == GEMINI_MODEL
        self._gemini_factory = gemini_factory or _default_gemini_factory
        self._claude_factory = claude_factory or _default_claude_factory
        self._sleep = sleep

    # ── Gemini ────────────────────────────────────────────────────────────────

    def gemini(self, prompt: str, system: str, temperature: float, *, tag: str,
               model: str = GEMINI_MODEL, _json: bool = False) -> str:
        from google.genai import types
        keys = _gemini_keys()
        if not keys:
            raise LLMError("GOOGLE_GENAI_API_KEY is not set")
        last: Exception | None = None
        for ki, key in enumerate(keys):
            client = self._gemini_factory(key)
            for attempt in range(3):
                self.meter.check()
                start = time.monotonic()
                try:
                    r = client.models.generate_content(
                        model=model, contents=prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=system, temperature=temperature,
                            max_output_tokens=65_000,
                            response_mime_type="application/json" if _json else None))
                except Exception as e:  # rate limits, 5xx, timeouts
                    last = e
                else:
                    u = r.usage_metadata
                    out_tokens = (u.candidates_token_count or 0) + (getattr(u, "thoughts_token_count", 0) or 0)
                    self.meter.add(tag, model, u.prompt_token_count or 0, out_tokens,
                                   time.monotonic() - start)
                    finish = _finish_name(r)
                    if finish == "MAX_TOKENS":
                        raise LLMError("output truncated (MAX_TOKENS)")
                    if r.text and finish in (None, "STOP"):
                        return r.text
                    last = LLMError(f"unusable response (finish_reason={finish}, empty={not r.text})")
                if not (ki == len(keys) - 1 and attempt == 2):
                    self._sleep(5 * 2 ** attempt)
        raise LLMError(f"Gemini failed on every key: {last}")

    def gemini_json(self, prompt: str, system: str, temperature: float, *, tag: str,
                    model: str = GEMINI_MODEL) -> Any:
        text = self.gemini(prompt, system, temperature, tag=tag, model=model, _json=True)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            text = self.gemini(prompt + JSON_RETRY_SUFFIX, system, temperature, tag=tag, model=model, _json=True)
            try:
                return json.loads(text)
            except json.JSONDecodeError as e:
                raise LLMError(f"invalid JSON twice: {e}") from e

    def summary_call(self, tag: str) -> Callable[[str, str], str]:
        return lambda user_prompt, system: self.gemini(user_prompt, system, 0.5, tag=tag)

    # ── Judge ─────────────────────────────────────────────────────────────────

    def judge_json(self, prompt: str, system: str, schema: dict, *, tag: str) -> dict:
        if self.judge_model != CLAUDE_JUDGE_MODEL:
            return self.gemini_json(
                prompt + "\n\nReturn JSON matching this schema:\n" + json.dumps(schema),
                system, 0.0, tag=tag)
        self.meter.check()
        start = time.monotonic()
        # Opus 5.5 rejects temperature; effort + structured output keep scoring consistent.
        resp = self._claude_factory().beta.messages.create(
            model=CLAUDE_JUDGE_MODEL, max_tokens=16_000,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            system=system,
            output_config={"effort": "high", "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": prompt}],
        )
        self.meter.add(tag, resp.model or CLAUDE_JUDGE_MODEL, resp.usage.input_tokens,
                       resp.usage.output_tokens, time.monotonic() - start)
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            raise LLMError(f"judge refused: {getattr(details, 'category', None)}")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMError(f"judge returned invalid JSON (stop_reason={resp.stop_reason})") from e
