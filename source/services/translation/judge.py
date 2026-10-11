"""AI judge: rubric scores, reference-free scores, blind pairwise comparison, key-idea coverage."""
from source.services.translation.languages import LanguageSpec
from source.services.translation.llm import LLMError

SCORE_METRICS = ["accuracy", "completeness", "fluency", "register", "terminology", "sense_idioms"]
FREE_METRICS = ["fluency", "register", "sense_idioms"]
CMP_METRICS = ["accuracy", "completeness", "fluency", "register", "sense_idioms", "overall"]

RUBRIC = {
    "accuracy": "5 = every claim matches the English; 1 = meaning changed or invented",
    "completeness": "5 = all ideas, stories and examples present; 1 = large parts missing",
    "fluency": "5 = grammatical and flows when read aloud; 1 = broken grammar",
    "register": "5 = simple, warm, spoken; 1 = textbook or stiff",
    "terminology": "5 = names and key terms consistent; 1 = the same term rendered several ways",
    "sense_idioms": ("5 = every sentence makes sense to a native reader and idioms are carried over by meaning; "
                     "1 = literal idioms or sentences that do not make sense"),
}


class JudgeError(LLMError):
    pass


def _system(spec: LanguageSpec, metrics: list[str], framing: str | None = None) -> str:
    lines = "\n".join(f"- {m}: {RUBRIC[m]}" for m in metrics if m in RUBRIC)
    framing = framing or f"{spec.name} translations of English book summaries"
    return (f"You are a strict, fair evaluator of {framing}, "
            f"written for native {spec.name} listeners of an audio app. Score each metric from 1 to 5 "
            f"using these anchors:\n{lines}\n"
            "Give a one-line reason per metric. List up to 5 concrete issues, each quoting the exact "
            f"{spec.name} text, the problem, and a suggested fix.")


def _scores_schema(metrics: list[str]) -> dict:
    metric = {"type": "object", "properties": {"score": {"type": "integer"}, "reason": {"type": "string"}},
              "required": ["score", "reason"], "additionalProperties": False}
    issue = {"type": "object",
             "properties": {"quote": {"type": "string"}, "problem": {"type": "string"},
                            "suggested_fix": {"type": "string"}, "metric": {"type": "string", "enum": metrics}},
             "required": ["quote", "problem", "suggested_fix", "metric"], "additionalProperties": False}
    return {"type": "object",
            "properties": {"scores": {"type": "object", "properties": {m: metric for m in metrics},
                                      "required": metrics, "additionalProperties": False},
                           "issues": {"type": "array", "items": issue}},
            "required": ["scores", "issues"], "additionalProperties": False}


def _validated(data: dict, metrics: list[str]) -> dict:
    try:
        scores = {m: data["scores"][m] for m in metrics}
    except (KeyError, TypeError) as e:
        raise JudgeError(f"judge response missing scores: {e}") from e
    for m, v in scores.items():
        s = v.get("score")
        if not isinstance(s, int) or isinstance(s, bool) or not 1 <= s <= 5:
            raise JudgeError(f"judge gave {m}={s!r}; expected an integer 1-5")
    return {"scores": scores, "issues": list(data.get("issues") or [])[:5]}


def score(llm, english_chapter: dict, translated_chapter: dict, spec: LanguageSpec, *, tag: str) -> dict:
    prompt = (f"English original:\n## {english_chapter['title']}\n{english_chapter['content']}\n\n"
              f"{spec.name} translation:\n## {translated_chapter['title']}\n{translated_chapter['content']}")
    data = llm.judge_json(prompt, _system(spec, SCORE_METRICS), _scores_schema(SCORE_METRICS), tag=tag)
    return _validated(data, SCORE_METRICS)


def score_book(llm, english: list[dict], translated: list[dict], spec: LanguageSpec, *, tag: str) -> dict:
    by_ch = {str(c["chapter"]): c for c in translated}
    chapters, weights, issues = {}, {}, []
    for e in english:
        ch = str(e["chapter"])
        chapters[ch] = score(llm, e, by_ch[ch], spec, tag=tag)
        weights[ch] = max(len(e["content"]), 1)
        issues += [{"chapter": ch, **i} for i in chapters[ch]["issues"]]
    total = sum(weights.values())
    mean = {m: round(sum(chapters[ch]["scores"][m]["score"] * w for ch, w in weights.items()) / total, 3)
            for m in SCORE_METRICS}
    low = {m: min(chapters[ch]["scores"][m]["score"] for ch in chapters) for m in SCORE_METRICS}
    return {"mean": mean, "min": low, "chapters": chapters, "issues": issues}


def score_free(llm, text: str, spec: LanguageSpec, *, tag: str) -> dict:
    prompt = f"{spec.name} text to evaluate (no reference is given; judge it as a native reader):\n\n{text}"
    system = _system(spec, FREE_METRICS, f"{spec.name} book summaries")
    data = llm.judge_json(prompt, system, _scores_schema(FREE_METRICS), tag=tag)
    return _validated(data, FREE_METRICS)


def _key_ideas_text(key_ideas_en: list[dict]) -> str:
    return "\n\n".join(f"{i + 1}. {k['title']}\n{k['content']}" for i, k in enumerate(key_ideas_en))


def compare(llm, key_ideas_en: list[dict], out_x: str, out_y: str, spec: LanguageSpec, *, rng,
            labels: tuple[str, str] = ("x", "y"), tag: str) -> dict:
    """Judge both orders; a label wins a metric only when both orders pick it, else tie. rng picks which runs first."""
    winner = {"type": "object", "properties": {"winner": {"type": "string", "enum": ["1", "2", "tie"]},
                                               "reason": {"type": "string"}},
              "required": ["winner", "reason"], "additionalProperties": False}
    schema = {"type": "object",
              "properties": {"metrics": {"type": "object", "properties": {m: winner for m in CMP_METRICS},
                                         "required": CMP_METRICS, "additionalProperties": False}},
              "required": ["metrics"], "additionalProperties": False}
    system = (f"You compare two {spec.name} summaries of the same English book. For each metric pick the "
              f"better output (\"1\" or \"2\") or \"tie\". 'accuracy' means faithful to the English key ideas. "
              f"Metrics: {', '.join(CMP_METRICS)}. Ignore length unless content is missing.")

    def run(first: str, second: str, first_label: str, second_label: str) -> tuple[dict, dict]:
        prompt = (f"English key ideas (reference):\n{_key_ideas_text(key_ideas_en)}\n\n"
                  f"=== Output 1 ===\n{first}\n\n=== Output 2 ===\n{second}")
        data = llm.judge_json(prompt, system, schema, tag=tag)
        to_label = {"1": first_label, "2": second_label, "tie": "tie"}
        try:
            return ({m: to_label[data["metrics"][m]["winner"]] for m in CMP_METRICS},
                    {m: data["metrics"][m].get("reason", "") for m in CMP_METRICS})
        except (KeyError, TypeError) as e:
            raise JudgeError(f"bad comparison response: {e}") from e

    runs = [(out_x, out_y, labels[0], labels[1]), (out_y, out_x, labels[1], labels[0])]
    if rng.random() < 0.5:
        runs.reverse()
    (w1, reasons), (w2, _) = (run(*r) for r in runs)
    winners = {m: w1[m] if w1[m] == w2[m] else "tie" for m in CMP_METRICS}
    return {"winners": winners, "reasons": reasons, "orders_agree": {m: w1[m] == w2[m] for m in CMP_METRICS}}


def key_idea_coverage(llm, key_ideas_en: list[dict], text: str, spec: LanguageSpec, *, tag: str) -> dict:
    item = {"type": "object",
            "properties": {"index": {"type": "integer"},
                           "status": {"type": "string", "enum": ["covered", "partial", "missing"]},
                           "note": {"type": "string"}},
            "required": ["index", "status", "note"], "additionalProperties": False}
    schema = {"type": "object", "properties": {"items": {"type": "array", "items": item}},
              "required": ["items"], "additionalProperties": False}
    system = (f"For each numbered English key idea, say whether the {spec.name} summary covers it "
              "(covered), covers it only in part (partial), or leaves it out (missing).")
    prompt = f"English key ideas:\n{_key_ideas_text(key_ideas_en)}\n\n{spec.name} summary:\n{text}"
    data = llm.judge_json(prompt, system, schema, tag=tag)
    status = {int(i["index"]): i["status"] for i in data.get("items", []) if isinstance(i.get("index"), int)}
    n = len(key_ideas_en)
    points = sum({"covered": 1.0, "partial": 0.5}.get(status.get(i + 1, "missing"), 0.0) for i in range(n))
    return {"items": data.get("items", []), "coverage": round(points / n, 3) if n else 0.0}


def ship_ready(checks_ok: bool, book_scores: dict) -> bool:
    m, low = book_scores["mean"], book_scores["min"]
    return (checks_ok
            and m["accuracy"] >= 4 and m["completeness"] >= 4 and m["sense_idioms"] >= 4
            and all(m[k] >= 3 for k in ("fluency", "register", "terminology"))
            and low["accuracy"] > 2 and low["sense_idioms"] > 2)
