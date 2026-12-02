"""Translate -> guard -> judge -> improve (max 2 rounds) -> gate, for one book in one language."""
import json
from datetime import datetime, timezone
from pathlib import Path

from source.services.translation.languages import get as get_spec
from source.services.translation.llm import LLM, CostMeter
from source.services.translation_v3 import config, guard, rulebook
from source.services.translation_v3.improve import Unit, improve_round, unacceptable
from source.services.translation_v3.judge import Judge, Runner
from source.services.translation_v3.translate import split_paragraphs, translate_chapters


def _mean(units: list[Unit], dim: str) -> float | None:
    vals = [u.score[dim] for u in units if u.score]
    return round(sum(vals) / len(vals), 2) if vals else None


def summarise(units: list[Unit]) -> dict:
    bad = [u for u in units if u.needs_work]
    return {
        "paragraphs": len(units),
        "unscored": sum(1 for u in units if not u.score),
        "unacceptable": sum(1 for u in units if unacceptable(u.score)),
        "guard_failures": sum(1 for u in units if u.guard_issues),
        "mean": {d: _mean(units, d) for d in config.DIMS},
        "share_at_target": round(sum(1 for u in units if u.score and min(u.score[d] for d in config.DIMS)
                                     >= config.TARGET_MIN) / max(len(units), 1), 3),
        # Paragraphs the judge never scored mean the judge was down: say so, do not call it a quality result.
        "status": ("judge_incomplete" if any(not u.score for u in units)
                   else "ready" if not bad else "needs_review"),
        "review_ids": [u.id for u in bad],
    }


def run(book: dict, lang: str, *, llm: LLM | None = None, judge_runner: Runner | None = None,
        allow_draft: bool = False, model: str | None = None, max_usd: float = 5.0,
        max_chapters: int | None = None, existing: list[dict] | None = None) -> dict:
    """book: {"title", "chapters": [{"chapter", "title", "content"}]}. Returns the full result dict.

    existing: an earlier translation, [{"chapter", "title", "content"}]. A chapter whose paragraph count matches
    the English is kept as the draft and only judged and improved; any other chapter is translated fresh."""
    spec = get_spec(lang)
    rb = rulebook.load(lang, allow_draft=allow_draft)
    model = model or config.model_for(lang)
    meter = llm.meter if llm else CostMeter(max_usd=max_usd)
    llm = llm or LLM(meter)
    judge = Judge(spec, rb, judge_runner)
    chapters = book["chapters"][:max_chapters] if max_chapters else book["chapters"]

    english = {str(c["chapter"]): split_paragraphs(c["content"]) for c in chapters}
    kept: dict[str, dict] = {}
    for c in existing or []:
        paras = split_paragraphs(c.get("content", ""))
        ch = str(c["chapter"])
        if ch in english and len(paras) == len(english[ch]):
            kept[ch] = {"chapter": ch, "title": guard.fix(c.get("title") or ""),
                        "paragraphs": [guard.fix(p, english[ch][i]) for i, p in enumerate(paras)],
                        "source": "existing"}
    fresh = [c for c in chapters if str(c["chapter"]) not in kept]
    made = {t["chapter"]: {**t, "source": "translated"}
            for t in (translate_chapters(llm, fresh, spec, rb, model=model, tag=f"v3:translate:{lang}")
                      if fresh else [])}
    translated = [kept.get(str(c["chapter"])) or made[str(c["chapter"])] for c in chapters]
    units: list[Unit] = []
    for ch in translated:
        for i, text in enumerate(ch["paragraphs"]):
            units.append(Unit(id=f"{ch['chapter']}:{i}", chapter=ch["chapter"], index=i,
                              english=english[ch["chapter"]][i], draft=text, text=text,
                              guard_issues=guard.issues(text, spec, rb, english[ch["chapter"]][i])))

    scores = judge.score([{"id": u.id, "english": u.english, "text": u.text} for u in units])
    for u in units:
        u.score = scores.get(u.id)
    getattr(llm, "checkpoint", lambda: None)()
    first = summarise(units)

    rounds = []
    for n in range(1, config.MAX_ROUNDS + 1):
        if not any(u.needs_work for u in units):
            break
        accepted = improve_round(llm, judge, spec, rb, units, model=model, tag=f"v3:improve:{lang}")
        rounds.append({"round": n, "accepted": accepted, **{k: v for k, v in summarise(units).items()
                                                            if k in ("unacceptable", "guard_failures")}})
    final = summarise(units)

    return {
        "engine": config.ENGINE_VERSION, "lang": lang, "title": book.get("title"),
        "model": model, "judge": config.JUDGE_MODEL, "rulebook": rb.tag, "rulebook_status": rb.status,
        "bar": {"unacceptable_max": config.UNACCEPTABLE_MAX, "target_min": config.TARGET_MIN},
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "first_pass": first, "rounds": rounds, "final": final, "judge_failures": judge.failures,
        "cost_usd": round(meter.total_usd, 4), "cost_by_route": meter.by_route(),
        "chapters": [{"chapter": ch["chapter"], "title": ch["title"], "source": ch["source"],
                      "paragraphs": [{"id": u.id, "text": u.text, "draft": u.draft, "score": u.score,
                                      "guard_issues": u.guard_issues, "history": u.history}
                                     for u in units if u.chapter == ch["chapter"]]} for ch in translated],
    }


def write(result: dict, out_dir: Path, slug: str) -> Path:
    d = out_dir / result["lang"]
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{slug}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    md = [f"# {result['title']}  ({result['lang']}, {result['model']}, rulebook {result['rulebook']})\n"]
    for ch in result["chapters"]:
        md.append(f"## {ch['title']}\n")
        md += [p["text"] + "\n" for p in ch["paragraphs"]]
    (d / f"{slug}.md").write_text("\n".join(md), encoding="utf-8")
    return path
