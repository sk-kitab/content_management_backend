"""Opus through Claude Code (`claude -p`) as the judge. A different model family from the translator.

Not meant for an unattended production gate: it uses the Claude Code subscription (see the plan, open decisions)."""
import json
import subprocess
import time
from typing import Callable

from source.services.translation.languages import LanguageSpec
from source.services.translation_v3 import config
from source.services.translation_v3.rulebook import Rulebook

DIMS = config.DIMS

SCORE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", *DIMS, "problem"],
        "properties": {"id": {"type": "string"},
                       **{d: {"type": "integer", "minimum": 1, "maximum": 5} for d in DIMS},
                       "problem": {"type": "string"}}}}},
}

PAIR_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["winner", "less_accurate", "reason"],
    "properties": {"winner": {"enum": ["A", "B", "tie"]},
                   "less_accurate": {"enum": ["A", "B", "none"]},
                   "reason": {"type": "string"}},
}

SCORE_SYSTEM = """You are a strict native-level {name} reviewer of English-to-{name} book summaries for an audio app.
The text is narrated aloud, so grade it as it would sound spoken. For each paragraph give integer scores 1-5:
- accuracy: 5 = every claim matches the English; 1 = meaning changed, dropped or invented.
- spoken_naturalness: 5 = a native storyteller would say it this way; 1 = stiff, literal or hard to say aloud.
- register_consistency: 5 = one steady register (simple, warm, spoken) from start to end; 1 = swings between
  colloquial and formal/written forms, or between ways of addressing the listener.
{module}
"problem": one short line naming the worst issue and quoting the {name} words, or "" if none.
Be a critical grader: most good machine translations deserve 3-4; use 5 only when nothing could be improved.
Return every id you were given, once."""

PAIR_SYSTEM = """You compare two {name} versions (A and B) of the same English paragraph, for an audio app.
Pick the one a native storyteller would rather narrate: natural when spoken, one steady register, simple words.
"winner": A, B, or tie. "less_accurate": the version that loses or changes meaning versus the English
(dropped qualifier, changed meaning, added content), or "none". Accuracy problems matter more than style.
"reason": one short line.
{module}"""

Runner = Callable[[str, str, dict], dict]   # (system, prompt, schema) -> parsed JSON


RETRY_WAITS = (20, 60, 180)     # seconds between attempts when `claude -p` fails (rate limit, outage)


def claude_runner(model: str = config.JUDGE_MODEL, sleep: Callable[[float], None] = time.sleep) -> Runner:
    def once(system: str, prompt: str, schema: dict) -> dict:
        cmd = ["claude", "-p", "--model", model, "--output-format", "json", "--json-schema", json.dumps(schema),
               "--system-prompt", system, "--tools", "", "--no-session-persistence",
               "--disable-slash-commands", "--setting-sources", "project"]
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=config.JUDGE_TIMEOUT_S)
        try:
            env = json.loads(r.stdout) if r.stdout.strip() else {}
        except json.JSONDecodeError:
            env = {}
        if r.returncode or env.get("is_error"):
            # The CLI reports its error (usage limit, overloaded ...) on stdout as JSON, not on stderr.
            msg = env.get("result") or r.stderr or r.stdout
            raise RuntimeError(f"claude exit {r.returncode}: {str(msg)[:300]}")
        data = env.get("structured_output")
        return data if data is not None else json.loads(env["result"])

    def run(system: str, prompt: str, schema: dict) -> dict:
        for wait in (*RETRY_WAITS, None):
            try:
                return once(system, prompt, schema)
            except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired):
                if wait is None:
                    raise
                sleep(wait)
    return run


def gemini_runner(llm, model: str, tag: str = "v3:judge") -> Runner:
    """Judge with a Gemini model (cost goes on the llm's meter). Pick a model other than the translator's:
    a model grading its own output scores it too high. LLM.gemini already retries with backoff."""
    def run(system: str, prompt: str, schema: dict) -> dict:
        try:
            got = llm.gemini_json(prompt + "\n\nReturn only JSON matching this schema:\n" + json.dumps(schema),
                                  system, 0.0, tag=tag, model=model)
        except Exception as e:     # LLMError, budget: surface as a judge failure, not a crash
            raise RuntimeError(f"gemini judge: {str(e)[:200]}") from e
        if not isinstance(got, dict):
            raise ValueError("judge returned non-object JSON")
        return got
    return run


class Judge:
    def __init__(self, spec: LanguageSpec, rb: Rulebook, runner: Runner | None = None):
        self.spec, self.rb = spec, rb
        self.run = runner or claude_runner()
        self.failures = 0      # judge calls that failed for good; a run with failures is not a quality result
        module = rb.module_text(spec)
        self._score_sys = SCORE_SYSTEM.format(name=spec.name, module=module)
        self._pair_sys = PAIR_SYSTEM.format(name=spec.name, module=module)

    def score(self, rows: list[dict]) -> dict[str, dict]:
        """rows: [{id, english, text}] -> {id: {accuracy, spoken_naturalness, register_consistency, problem}}.
        Missing ids after one retry are left out; the caller treats them as unscored (needs review)."""
        out: dict[str, dict] = {}
        for i in range(0, len(rows), config.JUDGE_BATCH):
            batch = rows[i:i + config.JUDGE_BATCH]
            want = {r["id"] for r in batch}
            payload = json.dumps({"paragraphs": [{"id": r["id"], "english": r["english"],
                                                  "translation": r["text"]} for r in batch]}, ensure_ascii=False)
            for _ in range(2):
                need = want - set(out)
                if not need:
                    break
                try:
                    got = self.run(self._score_sys, payload, SCORE_SCHEMA)["items"]
                except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired):
                    self.failures += 1
                    continue
                out.update({g["id"]: g for g in got if g.get("id") in need})
        return out

    def _pair_once(self, english: str, a: str, b: str) -> dict:
        prompt = json.dumps({"english": english, "A": a, "B": b}, ensure_ascii=False)
        return self.run(self._pair_sys, prompt, PAIR_SCHEMA)

    def rewrite_is_better(self, english: str, old: str, new: str) -> tuple[bool, str]:
        """Compare in both orders to cancel position bias. The rewrite must win at least once, never lose,
        and never be called less accurate."""
        res, err = [], None
        for a, b in ((old, new), (new, old)):      # both orders always run, so a batch run can queue both at once
            try:
                res.append(self._pair_once(english, a, b))
            except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
                err = e
        if err is not None:
            self.failures += 1
            return False, f"comparison failed: {err}"
        r1, r2 = res
        wins = (r1["winner"] == "B") + (r2["winner"] == "A")
        losses = (r1["winner"] == "A") + (r2["winner"] == "B")
        worse = r1["less_accurate"] == "B" or r2["less_accurate"] == "A"
        ok = wins >= 1 and losses == 0 and not worse
        return ok, f"{r1['reason']} | {r2['reason']}"
