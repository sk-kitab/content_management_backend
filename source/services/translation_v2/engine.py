"""Translation v2 engine. translate_book is the sync core (all API work, no DB); run() wraps it with Neon I/O."""
import asyncio
import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv

from source.services.translation.languages import get as get_spec
from source.services.translation.llm import CLAUDE_JUDGE_MODEL, BudgetExceeded, CostMeter, LLM
from source.services.translation_v2 import entities, glossary, mask, postedit, qa, refine, segment, store
from source.services.translation_v2.config import (BACKEND, DRIFT_MIN, ENGINE_VERSION, ENTITY_DIR, GLOSSARY_DIR,
                                                   SARVAM_CODES, WORK_DIR)
from source.services.translation_v2.embed import GeminiEmbedder
from source.services.translation_v2.sarvam import SarvamClient, SarvamQuotaError


@dataclass
class Deps:
    llm: Any
    sarvam: Any
    embedder: Any
    meter: CostMeter
    glossary_dir: Path
    entity_dir: Path
    work_dir: Path


@dataclass
class BookOutput:
    status: str
    reasons: list[str]
    scores: dict
    paragraphs: list[dict]
    summary_chapters: dict
    title: str
    author: str | None
    source_hash: str


class WorkCache:
    """Per (book, language) step results on disk, keyed by ENGINE_VERSION + inputs, so a crash resumes."""

    def __init__(self, root: Path | None):
        self.root = Path(root) if root else None

    def get_or(self, name: str, key_parts, fn: Callable[[], Any], keep: Callable[[Any], bool] = lambda v: True) -> Any:
        if self.root is None:
            return fn()
        key = hashlib.sha256(json.dumps([ENGINE_VERSION, key_parts], ensure_ascii=False, sort_keys=True)
                             .encode()).hexdigest()
        path = self.root / f"{name}.json"
        if path.exists():
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
                if d.get("key") == key:
                    return d["value"]
            except (json.JSONDecodeError, AttributeError, KeyError):
                pass    # truncated or foreign file: treat as a miss
        value = fn()
        if not keep(value):
            return value
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"key": key, "value": value}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return value

    def clear(self) -> None:
        if self.root and self.root.exists():
            shutil.rmtree(self.root)


def pair_cost(meter: CostMeter, linear_id: str, lang: str) -> float:
    with meter._lock:
        return sum(row["usd"] for tag, row in meter.by_tag.items() if tag.split("|")[1:3] == [linear_id, lang])


def _problems(fails: list[str], issues: list[dict], d: float | None) -> list[str]:
    out = list(fails)
    out += [f"{i['severity']} {i['category']}: \"{i['quote']}\" -> {i['fix']}"
            for i in issues if i["severity"] in ("major", "critical")]
    if d is not None and d < DRIFT_MIN:
        out.append(f"meaning drift (back-translation similarity {d:.2f}); re-check the meaning against the English")
    return out


def translate_book(deps: Deps, *, linear_id: str, title: str, author: str | None, chapters, lang: str,
                   prev: dict[str, dict] | None, cache: WorkCache, prev_scores: dict | None = None) -> BookOutput:
    spec = get_spec(lang)
    code = SARVAM_CODES[lang]
    t = lambda step, extra=None: f"{step}|{linear_id}|{lang}" + (f"|{extra}" if extra else "")  # noqa: E731
    prev = prev or {}

    paras = segment.segment(chapters)
    trans = [p for p in paras if p.translatable]
    work = [p for p in trans if prev.get(p.para_id, {}).get("source_hash") != p.source_hash]
    work_ids = {p.para_id for p in work}
    english_text = "\n\n".join(p.text for p in trans)

    # Entities, glossary, renders
    ents = entities.extract(deps.llm, linear_id, title, author, english_text, deps.entity_dir,
                            tag=f"entities|{linear_id}|*")
    g = glossary.ensure(deps.llm, spec, ents.concepts, deps.glossary_dir, tag=t("glossary"))
    rend = entities.renders(deps.llm, ents, spec, g, deps.entity_dir, linear_id, tag=t("renders"))
    gslice = glossary.slice_for(g, english_text)
    if prev and prev_scores:
        # partial re-run: keep the base version's renders/terms so unchanged paragraphs stay consistent
        if isinstance(prev_scores.get("renders"), dict):
            rend = {**rend, **prev_scores["renders"]}
        if isinstance(prev_scores.get("glossary_slice"), dict):
            gslice = {**gslice, **{k: v for k, v in prev_scores["glossary_slice"].items() if k in gslice}}
    allowed = entities.latin_words(rend.values())
    mask_texts = ents.mask_texts()

    # Sarvam draft (masked), re-sending unmasked when a token is lost
    masked = {p.para_id: mask.mask(p.text, mask_texts) for p in work}
    outs = cache.get_or("sarvam", [lang, [masked[p.para_id][0] for p in work]],
                        lambda: deps.sarvam.translate([masked[p.para_id][0] for p in work], code, tag=t("sarvam")))
    drafts: dict[str, str] = {}
    lost_ps = []
    for p, out in zip(work, outs):
        text, lost = mask.restore(out, masked[p.para_id][1], rend)
        if lost:
            lost_ps.append(p)
        else:
            drafts[p.para_id] = text
    if lost_ps:
        outs2 = cache.get_or("sarvam_unmasked", [lang, [p.text for p in lost_ps]],
                             lambda: deps.sarvam.translate([p.text for p in lost_ps], code, tag=t("sarvam")))
        drafts.update({p.para_id: o for p, o in zip(lost_ps, outs2)})

    # Post-edit per touched chapter
    final = {p.para_id: prev[p.para_id]["final_text"] for p in trans if p.para_id not in work_ids}
    postedited: dict[str, str] = {}
    reasons: list[str] = []
    touched = list(dict.fromkeys(p.chapter_key for p in work))
    by_ch: dict[str, list] = {}
    for p in trans:
        by_ch.setdefault(p.chapter_key, []).append(p)
    for ck in touched:
        rows = [{"id": p.para_id, "english": p.text, "editable": p.para_id in work_ids,
                 "draft": drafts[p.para_id] if p.para_id in work_ids else final[p.para_id]} for p in by_ch[ck]]
        res = cache.get_or(f"postedit.{ck}", [lang, rows, gslice, rend],
                           lambda: postedit.postedit_chapter(deps.llm, spec, rows, gslice, rend, tag=t("postedit", f"c{ck}")),
                           keep=lambda v: not v["fallback"])
        if res["fallback"]:
            reasons.append(f"postedit_fallback:c{ck}")
        postedited.update(res["paragraphs"])
        final.update(res["paragraphs"])

    # QA on the working set
    expected = {p.para_id: [rend[e] for e in mask.present(p.text, mask_texts) if e in rend] for p in trans}
    src = {p.para_id: p for p in trans}
    fails = {p.para_id: qa.para_failures(p.text, final[p.para_id], expected[p.para_id], allowed) for p in trans}
    dr = cache.get_or("drift", [lang, {pid: final[pid] for pid in sorted(work_ids)}],
                      lambda: qa.drift(deps.sarvam, deps.embedder, lang,
                                       {pid: (src[pid].text, final[pid]) for pid in sorted(work_ids)}, tag=t("drift")))
    issues: dict[str, list | None] = {pid: prev[pid].get("issues") for pid in final if pid not in work_ids}
    unjudged: list[str] = []
    carry = {p.para_id for p in trans if p.para_id not in work_ids and issues[p.para_id] is None}

    def judge(ck: str, ids: list[str], name: str):
        rows = [{"id": p.para_id, "english": p.text, "translation": final[p.para_id]} for p in by_ch[ck]]
        got = cache.get_or(name, [lang, rows, ids],
                           lambda: qa.judge_chapter(deps.llm, spec, rows, ids, tag=t("judge", f"c{ck}")),
                           keep=lambda v: v is not None)
        if got is None:
            if f"c{ck}" not in unjudged:
                unjudged.append(f"c{ck}")
            for pid in ids:
                issues[pid] = None
            return
        for pid in ids:
            issues[pid] = [i for i in got if i["para_id"] == pid]

    judge_cks = list(dict.fromkeys(touched + [p.chapter_key for p in trans if p.para_id in carry]))
    for ck in judge_cks:
        jids = [p.para_id for p in by_ch[ck] if p.para_id in work_ids or p.para_id in carry]
        judge(ck, jids, f"judge.{ck}")

    # One refine round
    refined: set[str] = set()
    for ck in touched:
        rows = []
        for p in by_ch[ck]:
            if p.para_id not in work_ids:
                continue
            probs = _problems(fails[p.para_id], issues.get(p.para_id) or [], dr.get(p.para_id, {}).get("drift"))
            if probs:
                rows.append({"id": p.para_id, "english": p.text, "current": final[p.para_id], "problems": probs})
        if not rows:
            continue
        fixed = cache.get_or(f"refine.{ck}", [lang, rows],
                             lambda: refine.refine_chapter(deps.llm, spec, rows, gslice, rend, tag=t("refine", f"c{ck}")))
        if not fixed:
            continue
        final.update(fixed)
        refined |= set(fixed)
        for pid in fixed:
            fails[pid] = qa.para_failures(src[pid].text, final[pid], expected[pid], allowed)
        dr.update(cache.get_or(f"drift.refine.{ck}", [lang, fixed],
                               lambda: qa.drift(deps.sarvam, deps.embedder, lang,
                                                {pid: (src[pid].text, final[pid]) for pid in fixed}, tag=t("drift"))))
        judge(ck, sorted(fixed), f"judge.refine.{ck}")

    # Book-level QA and gate
    ids = [p.para_id for p in trans]
    final_text = "\n\n".join(final.get(pid, "") for pid in ids)
    checks = qa.book_checks(final_text, spec, allowed, ids, [pid for pid in ids if final.get(pid, "").strip()])
    gpct = qa.glossary_adherence([(src[pid].text, final.get(pid, "")) for pid in ids], gslice)
    all_issues = [i for pid in ids for i in (issues.get(pid) or [])]
    words = sum(len(p.text.split()) for p in trans)
    mqm, counts = qa.mqm_score(all_issues, words)
    drift_all = {pid: (dr[pid]["drift"] if pid in dr else prev.get(pid, {}).get("drift")) for pid in ids}
    para_reasons = [f"para:{pid}:{f}" for pid in sorted(fails) for f in fails[pid]]
    status, reasons = qa.gate(lang, checks, gpct, mqm, counts, drift_all, unjudged, reasons + para_reasons)

    rows_out = []
    for p in paras:
        pid = p.para_id
        old = prev.get(pid, {})
        changed = pid in work_ids
        rows_out.append({
            "para_id": pid, "kind": p.kind, "source_hash": p.source_hash, "source_text": p.text,
            "sarvam_text": drafts.get(pid) if changed else old.get("sarvam_text"),
            "postedit_text": postedited.get(pid) if changed else old.get("postedit_text"),
            "final_text": final.get(pid, "") if p.translatable else "",
            "back_translation": dr[pid]["back_translation"] if pid in dr else old.get("back_translation"),
            "drift": drift_all.get(pid),
            "issues": (issues.get(pid) if p.translatable else []),
            "refined": pid in refined if changed else bool(old.get("refined")),
        })
    en_len = sum(len(p.text) for p in trans)
    scores = {"mqm": mqm, **counts, "glossary_pct": gpct,
              "drift_min": min((d for d in drift_all.values() if d is not None), default=None),
              "length_ratio": round(sum(len(final.get(pid, "")) for pid in ids) / max(en_len, 1), 3),
              "checks": qa.v1.to_json(checks), "unjudged": unjudged, "refined": sorted(refined),
              "judge_model": deps.llm.judge_model, "renders": rend, "glossary_slice": gslice}
    return BookOutput(status, reasons, scores, rows_out, segment.assemble(paras, final, spec),
                      rend.get(title, title), rend.get(author, author) if author else None, segment.book_hash(paras))


@dataclass
class TranslationResult:
    linear_id: str
    lang: str
    status: str
    reasons: list[str] = field(default_factory=list)
    version: int | None = None
    cost_usd: float = 0.0
    skipped: bool = False


def build_deps(max_usd: float = float("inf")) -> Deps:
    load_dotenv(BACKEND / ".env")   # LLM/Sarvam read keys from os.environ
    if not os.getenv("ANTHROPIC_API_KEY"):
        # spec: the judge must be a different model family from the Gemini post-editor; never fall back silently
        raise RuntimeError("ANTHROPIC_API_KEY is not set: translation v2 requires the Claude judge "
                           f"({CLAUDE_JUDGE_MODEL}); refusing to fall back to a Gemini judge")
    meter = CostMeter(max_usd=max_usd)
    return Deps(llm=LLM(meter, judge_model=CLAUDE_JUDGE_MODEL), sarvam=SarvamClient(meter),
                embedder=GeminiEmbedder(), meter=meter, glossary_dir=GLOSSARY_DIR, entity_dir=ENTITY_DIR,
                work_dir=WORK_DIR)


async def run(session_factory, deps: Deps, linear_id: str, lang: str, *, force: bool = False) -> TranslationResult:
    async with session_factory() as s:
        en = await store.load_english(s, linear_id)
        if en is None or not en.summary_chapters:
            raise ValueError(f"No English summary_chapters for {linear_id}")
        h = segment.book_hash(segment.segment(en.summary_chapters))
        last = await store.latest(s, linear_id, lang)
        if last and not force and last.status in ("ready", "needs_review") and last.source_hash == h:
            return TranslationResult(linear_id, lang, last.status, last.reasons or [], last.version,
                                     float(last.cost_usd or 0), skipped=True)
        base = None if force else await store.latest(s, linear_id, lang, statuses=store.SUCCESS)
        prev = await store.paragraph_dicts(s, base.id) if base else None

    cache = WorkCache(deps.work_dir / linear_id / lang)
    before = pair_cost(deps.meter, linear_id, lang)
    try:
        out = await asyncio.to_thread(translate_book, deps, linear_id=linear_id, title=en.title, author=en.author,
                                      chapters=en.summary_chapters, lang=lang, prev=prev, cache=cache,
                                      prev_scores=base.scores if base else None)
    except (BudgetExceeded, SarvamQuotaError) as e:
        async with session_factory() as s:
            await store.save_failed(s, linear_id=linear_id, lang=lang, source_hash=h,
                                    reason="budget" if isinstance(e, BudgetExceeded) else f"sarvam_quota: {e}",
                                    cost_usd=pair_cost(deps.meter, linear_id, lang) - before)
        raise
    except Exception as e:
        async with session_factory() as s:
            t = await store.save_failed(s, linear_id=linear_id, lang=lang, source_hash=h, reason=f"error: {e}",
                                        cost_usd=pair_cost(deps.meter, linear_id, lang) - before)
        return TranslationResult(linear_id, lang, "failed", [f"error: {e}"], t.version)

    cost = pair_cost(deps.meter, linear_id, lang) - before
    try:
        async with session_factory() as s:
            en = await store.load_english(s, linear_id)
            t = await store.save_version(s, english=en, lang=lang, out=out, cost_usd=cost)
    except Exception as e:   # e.g. refusing to overwrite a curated summaries row; nothing was written
        async with session_factory() as s:
            t = await store.save_failed(s, linear_id=linear_id, lang=lang, source_hash=h,
                                        reason=f"error: {e}", cost_usd=cost)
        return TranslationResult(linear_id, lang, "failed", [f"error: {e}"], t.version, cost)
    cache.clear()
    return TranslationResult(linear_id, lang, out.status, out.reasons, t.version, cost)
