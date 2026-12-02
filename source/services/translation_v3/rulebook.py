"""Per-language rulebook: loaded from rulebooks/<lang>.json, turned into the language module of the prompt."""
import json
from dataclasses import dataclass, field

from source.services.translation.languages import LanguageSpec, get as get_spec
from source.services.translation_v3.config import RULEBOOK_DIR


class RulebookNotApproved(RuntimeError):
    pass


@dataclass
class Rulebook:
    lang: str
    version: str
    status: str                       # "draft" | "approved"
    signed_off_by: str | None
    rules: list[str]
    extra_avoid_pairs: list[list[str]] = field(default_factory=list)
    ban_words: list[str] = field(default_factory=list)
    approved_terms: dict[str, str] = field(default_factory=dict)   # English term -> target-language term
    examples: list[dict] = field(default_factory=list)             # [{"english": ..., "target": ...}]
    observed_problems: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)

    @property
    def tag(self) -> str:
        return f"{self.lang}@{self.version}"

    def avoid_pairs(self, spec: LanguageSpec) -> list[tuple[str, str]]:
        return [*spec.avoid_use, *[tuple(p) for p in self.extra_avoid_pairs]]

    def module_text(self, spec: LanguageSpec) -> str:
        """The language-specific part of the system prompt."""
        out = [f"**{spec.name} rules (rulebook {self.tag}):**"]
        out += [f"* {r}" for r in self.rules]
        pairs = self.avoid_pairs(spec)
        if pairs:
            out.append("* Prefer everyday words (formal -> everyday): "
                       + "; ".join(f"{a} -> {b}" for a, b in pairs) + ".")
        if self.ban_words:
            out.append("* Never use these words: " + ", ".join(self.ban_words) + ".")
        if self.approved_terms:
            out.append("* Approved terms (use exactly): "
                       + "; ".join(f"{k} = {v}" for k, v in self.approved_terms.items()) + ".")
        if self.observed_problems:
            out.append("* Mistakes seen in earlier translations of this language, do not repeat them:")
            out += [f"    - {p}" for p in self.observed_problems]
        if self.examples:
            out.append("\n**Examples of the voice we want:**")
            for i, ex in enumerate(self.examples, 1):
                out.append(f"Example {i}\nEnglish: {ex['english']}\n{spec.name}: {ex['target']}")
        return "\n".join(out)


def load(lang: str, *, allow_draft: bool = False) -> Rulebook:
    get_spec(lang)  # raises KeyError for an unknown language
    d = json.loads((RULEBOOK_DIR / f"{lang}.json").read_text(encoding="utf-8"))
    rb = Rulebook(lang=d["lang"], version=d["version"], status=d["status"], signed_off_by=d.get("signed_off_by"),
                  rules=d["rules"], extra_avoid_pairs=d.get("extra_avoid_pairs", []),
                  ban_words=d.get("ban_words", []), approved_terms=d.get("approved_terms", {}),
                  examples=d.get("examples", []), observed_problems=d.get("observed_problems", []),
                  open_questions=d.get("open_questions", []))
    if rb.status != "approved" and not allow_draft:
        raise RulebookNotApproved(
            f"{lang} rulebook {rb.version} is '{rb.status}': a native lead must sign it off "
            f"(or pass allow_draft=True for a test run)")
    return rb
