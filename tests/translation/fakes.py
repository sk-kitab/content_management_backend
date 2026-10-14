"""Scripted LLM for tests: responders are matched on the tag prefix."""
import json

from source.services.translation.llm import CostMeter


class FakeLLM:
    judge_model = "fake-judge"
    same_model_judge = False

    def __init__(self, responders: dict | None = None, meter: CostMeter | None = None):
        self.responders = responders or {}
        self.meter = meter or CostMeter()
        self.calls: list[tuple[str, str, str]] = []   # (kind, tag, prompt)
        self.models: dict[str, str] = {}               # tag -> Gemini model of its last call

    def _respond(self, kind, prompt, system, tag):
        self.meter.check()
        self.calls.append((kind, tag, prompt))
        for prefix, fn in self.responders.items():
            if tag.startswith(prefix):
                out = fn(prompt, system)
                self.meter.add(tag, "gemini-2.5-pro", 1000, 1000, 0.1)
                return out
        raise AssertionError(f"no responder for tag {tag!r}")

    def gemini(self, prompt, system, temperature, *, tag, model="gemini-2.5-pro"):
        self.models[tag] = model
        out = self._respond("text", prompt, system, tag)
        return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)

    def gemini_json(self, prompt, system, temperature, *, tag, model="gemini-2.5-pro"):
        self.models[tag] = model
        out = self._respond("json", prompt, system, tag)
        return json.loads(out) if isinstance(out, str) else out

    def judge_json(self, prompt, system, schema, *, tag):
        return self._respond("judge", prompt, system, tag)

    def summary_call(self, tag):
        return lambda user_prompt, system: self.gemini(user_prompt, system, 0.5, tag=tag)
