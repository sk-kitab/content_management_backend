"""The improvement agent: rewrite a paragraph that is below the bar, keep it only if it is really better."""
from dataclasses import dataclass, field

from source.services.translation.languages import LanguageSpec
from source.services.translation.llm import LLM, LLMError
from source.services.translation_v3 import config, guard
from source.services.translation_v3.judge import Judge
from source.services.translation_v3.prompt import improve_prompt, improve_system
from source.services.translation_v3.rulebook import Rulebook


def unacceptable(score: dict | None) -> bool:
    """No score counts as unacceptable: an unscored paragraph is never shipped silently."""
    if not score:
        return True
    return min(score[d] for d in config.DIMS) <= config.UNACCEPTABLE_MAX


@dataclass
class Unit:
    id: str                    # "<chapter>:<index>"
    chapter: str
    index: int
    english: str
    draft: str                 # first Gemini translation
    text: str                  # current best
    score: dict | None = None
    guard_issues: list[str] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)   # one entry per rewrite attempt

    @property
    def needs_work(self) -> bool:
        return unacceptable(self.score) or bool(self.guard_issues)

    def problems(self) -> list[str]:
        out = list(self.guard_issues)
        if self.score and self.score.get("problem"):
            out.append(self.score["problem"])
        return out


def rewrite(llm: LLM, spec: LanguageSpec, rb: Rulebook, unit: Unit, before: str, after: str, *,
            model: str, tag: str) -> str | None:
    try:
        got = llm.gemini_json(improve_prompt(spec.name, unit.english, unit.text, unit.problems(), before, after),
                              improve_system(spec, rb), config.IMPROVE_TEMPERATURE, tag=tag, model=model)
    except LLMError:
        return None
    text = got.get("text") if isinstance(got, dict) else None
    return guard.fix(text, unit.english) if isinstance(text, str) and text.strip() else None


def improve_round(llm: LLM, judge: Judge, spec: LanguageSpec, rb: Rulebook, units: list[Unit], *,
                  model: str, tag: str) -> int:
    """One round over the units that still need work. Returns how many rewrites were accepted.
    Accepted units are re-scored so the next round, and the final gate, see real numbers.
    Three phases (rewrite, compare, re-score); each is independent per unit and ends in a checkpoint, which
    is a no-op for live calls and lets the batch runner queue a whole phase at once. Neighbour context comes
    from the texts at the start of the round, so the prompts do not depend on the order units are handled."""
    checkpoint = getattr(llm, "checkpoint", lambda: None)
    snap = [u.text for u in units]
    todo = [(i, u) for i, u in enumerate(units) if u.needs_work]
    cands = {}
    for i, u in todo:
        before = snap[i - 1] if i > 0 and units[i - 1].chapter == u.chapter else ""
        after = snap[i + 1] if i + 1 < len(units) and units[i + 1].chapter == u.chapter else ""
        cands[u.id] = rewrite(llm, spec, rb, u, before, after, model=model, tag=tag)
    checkpoint()
    accepted: list[Unit] = []
    for _, u in todo:
        new = cands[u.id]
        if not new or new == u.text:
            u.history.append({"accepted": False, "reason": "no usable rewrite"})
            continue
        new_issues = guard.issues(new, spec, rb, u.english)
        if len(new_issues) > len(u.guard_issues):
            u.history.append({"accepted": False, "reason": f"rewrite failed guard: {new_issues}"})
            continue
        better, why = judge.rewrite_is_better(u.english, u.text, new)
        u.history.append({"accepted": better, "reason": why, "candidate": new})
        if better:
            u.text, u.guard_issues = new, new_issues
            accepted.append(u)
    checkpoint()
    if accepted:
        scores = judge.score([{"id": u.id, "english": u.english, "text": u.text} for u in accepted])
        for u in accepted:
            u.score = scores.get(u.id)
        checkpoint()
    return len(accepted)
