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


@dataclass
class _Job:
    """Fixed inputs of one translate_book call, shared by every stage."""
    deps: Deps
    cache: WorkCache
    linear_id: str
    lang: str
    spec: Any
    code: str                     # Sarvam language code
    prev: dict[str, dict]         # base version's paragraph rows by para_id
    paras: list                   # every segment, in book order
    trans: list                   # the translatable ones
    work: list                    # translatable and new or changed since the base version
    work_ids: set[str]
    by_ch: dict[str, list]        # chapter key -> translatable paragraphs
    src: dict[str, Any]           # para_id -> translatable paragraph
    touched: list[str]            # chapter keys with work, in book order

    def tag(self, step: str, extra: str | None = None) -> str:
        return f"{step}|{self.linear_id}|{self.lang}" + (f"|{extra}" if extra else "")


@dataclass
class _Terms:
    renders: dict[str, str]
    gslice: dict[str, str]
    allowed: set[str]             # Latin words the renders legitimately contain
    mask_texts: list[str]
    expected: dict[str, list[str]]  # para_id -> renders that must appear in its translation


@dataclass
class _Review:
    fails: dict[str, list[str]]
    drift: dict[str, dict]
    issues: dict[str, list | None]  # None = not judged
    unjudged: list[str] = field(default_factory=list)


def translate_book(deps: Deps, *, linear_id: str, title: str, author: str | None, chapters, lang: str,
                   prev: dict[str, dict] | None, cache: WorkCache, prev_scores: dict | None = None) -> BookOutput:
    job = _plan(deps, cache, linear_id, lang, chapters, prev or {})
    terms = _terms(job, title, author, prev_scores)
    drafts = _sarvam_drafts(job, terms)
    final, postedited, reasons = _postedit(job, terms, drafts)
    review = _review(job, terms, final)
    refined = _refine(job, terms, final, review)
    drift = _drift_by_para(job, review)
    status, reasons, scores = _gate(job, terms, final, review, drift, refined, reasons)
    rows = _paragraph_rows(job, drafts, postedited, final, review, drift, refined)
    rend = terms.renders
    return BookOutput(status, reasons, scores, rows, segment.assemble(job.paras, final, job.spec),
                      rend.get(title, title), rend.get(author, author) if author else None,
                      segment.book_hash(job.paras))


def _plan(deps: Deps, cache: WorkCache, linear_id: str, lang: str, chapters, prev: dict[str, dict]) -> _Job:
    spec, code = get_spec(lang), SARVAM_CODES[lang]
    paras = segment.segment(chapters)
    trans = [p for p in paras if p.translatable]
    work = [p for p in trans if prev.get(p.para_id, {}).get("source_hash") != p.source_hash]
    by_ch: dict[str, list] = {}
    for p in trans:
        by_ch.setdefault(p.chapter_key, []).append(p)
    return _Job(deps, cache, linear_id, lang, spec, code, prev, paras, trans, work, {p.para_id for p in work},
                by_ch, {p.para_id: p for p in trans}, list(dict.fromkeys(p.chapter_key for p in work)))


def _terms(job: _Job, title: str, author: str | None, prev_scores: dict | None) -> _Terms:
    """Entities, glossary and how each entity is written in the target language."""
    english_text = "\n\n".join(p.text for p in job.trans)
    ents = entities.extract(job.deps.llm, job.linear_id, title, author, english_text, job.deps.entity_dir,
                            tag=f"entities|{job.linear_id}|*")
    g = glossary.ensure(job.deps.llm, job.spec, ents.concepts, job.deps.glossary_dir, tag=job.tag("glossary"))
    rend = entities.renders(job.deps.llm, ents, job.spec, g, job.deps.entity_dir, job.linear_id, tag=job.tag("renders"))
    gslice = glossary.slice_for(g, english_text)
    if job.prev and prev_scores:
        # partial re-run: keep the base version's renders/terms so unchanged paragraphs stay consistent
        if isinstance(prev_scores.get("renders"), dict):
            rend = {**rend, **prev_scores["renders"]}
        if isinstance(prev_scores.get("glossary_slice"), dict):
            gslice = {**gslice, **{k: v for k, v in prev_scores["glossary_slice"].items() if k in gslice}}
    mask_texts = ents.mask_texts()
    expected = {p.para_id: [rend[e] for e in mask.present(p.text, mask_texts) if e in rend] for p in job.trans}
    return _Terms(rend, gslice, entities.latin_words(rend.values()), mask_texts, expected)


def _sarvam_drafts(job: _Job, terms: _Terms) -> dict[str, str]:
    """Sarvam draft (masked), re-sending unmasked when a token is lost."""
    masked = {p.para_id: mask.mask(p.text, terms.mask_texts) for p in job.work}
    texts = [masked[p.para_id][0] for p in job.work]
    outs = job.cache.get_or("sarvam", [job.lang, texts],
                            lambda: job.deps.sarvam.translate(texts, job.code, tag=job.tag("sarvam")))
    drafts: dict[str, str] = {}
    lost_ps = []
    for p, out in zip(job.work, outs):
        text, lost = mask.restore(out, masked[p.para_id][1], terms.renders)
        if lost:
            lost_ps.append(p)
        else:
            drafts[p.para_id] = text
    if lost_ps:
        plain = [p.text for p in lost_ps]
        outs2 = job.cache.get_or("sarvam_unmasked", [job.lang, plain],
                                 lambda: job.deps.sarvam.translate(plain, job.code, tag=job.tag("sarvam")))
        drafts.update({p.para_id: o for p, o in zip(lost_ps, outs2)})
    return drafts


def _postedit(job: _Job, terms: _Terms, drafts: dict[str, str]) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """Post-edit per touched chapter. Returns (final texts for every translatable paragraph, post-edits, reasons)."""
    final = {p.para_id: job.prev[p.para_id]["final_text"] for p in job.trans if p.para_id not in job.work_ids}
    postedited: dict[str, str] = {}
    reasons: list[str] = []
    for ck in job.touched:
        rows = [{"id": p.para_id, "english": p.text, "editable": p.para_id in job.work_ids,
                 "draft": drafts[p.para_id] if p.para_id in job.work_ids else final[p.para_id]}
                for p in job.by_ch[ck]]
        res = job.cache.get_or(f"postedit.{ck}", [job.lang, rows, terms.gslice, terms.renders],
                               lambda: postedit.postedit_chapter(job.deps.llm, job.spec, rows, terms.gslice,
                                                                 terms.renders, tag=job.tag("postedit", f"c{ck}")),
                               keep=lambda v: not v["fallback"])
        if res["fallback"]:
            reasons.append(f"postedit_fallback:c{ck}")
        postedited.update(res["paragraphs"])
        final.update(res["paragraphs"])
    return final, postedited, reasons


def _review(job: _Job, terms: _Terms, final: dict[str, str]) -> _Review:
    """QA on the working set: checks, drift, and the judge (also for carried paragraphs never judged)."""
    fails = {p.para_id: qa.para_failures(p.text, final[p.para_id], terms.expected[p.para_id], terms.allowed)
             for p in job.trans}
    drift = _drift(job, final, "drift", sorted(job.work_ids))
    issues = {pid: job.prev[pid].get("issues") for pid in final if pid not in job.work_ids}
    review = _Review(fails, drift, issues)
    carry = {p.para_id for p in job.trans if p.para_id not in job.work_ids and issues[p.para_id] is None}
    for ck in dict.fromkeys(job.touched + [p.chapter_key for p in job.trans if p.para_id in carry]):
        ids = [p.para_id for p in job.by_ch[ck] if p.para_id in job.work_ids or p.para_id in carry]
        _judge(job, final, review, ck, ids, f"judge.{ck}")
    return review


def _drift(job: _Job, final: dict[str, str], name: str, pids: list[str]) -> dict[str, dict]:
    return job.cache.get_or(name, [job.lang, {pid: final[pid] for pid in pids}],
                            lambda: qa.drift(job.deps.sarvam, job.deps.embedder, job.lang,
                                             {pid: (job.src[pid].text, final[pid]) for pid in pids},
                                             tag=job.tag("drift")))


def _judge(job: _Job, final: dict[str, str], review: _Review, ck: str, ids: list[str], name: str) -> None:
    """Judge `ids` with chapter ck as context; on judge failure mark them unjudged (issues None)."""
    rows = [{"id": p.para_id, "english": p.text, "translation": final[p.para_id]} for p in job.by_ch[ck]]
    got = job.cache.get_or(name, [job.lang, rows, ids],
                           lambda: qa.judge_chapter(job.deps.llm, job.spec, rows, ids, tag=job.tag("judge", f"c{ck}")),
                           keep=lambda v: v is not None)
    if got is None:
        if f"c{ck}" not in review.unjudged:
            review.unjudged.append(f"c{ck}")
        for pid in ids:
            review.issues[pid] = None
        return
    for pid in ids:
        review.issues[pid] = [i for i in got if i["para_id"] == pid]


def _refine(job: _Job, terms: _Terms, final: dict[str, str], review: _Review) -> set[str]:
    """One refine round over flagged working paragraphs; updates final and review in place."""
    refined: set[str] = set()
    for ck in job.touched:
        rows = []
        for p in job.by_ch[ck]:
            if p.para_id not in job.work_ids:
                continue
            probs = _problems(review.fails[p.para_id], review.issues.get(p.para_id) or [],
                              review.drift.get(p.para_id, {}).get("drift"))
            if probs:
                rows.append({"id": p.para_id, "english": p.text, "current": final[p.para_id], "problems": probs})
        if not rows:
            continue
        fixed = job.cache.get_or(f"refine.{ck}", [job.lang, rows],
                                 lambda: refine.refine_chapter(job.deps.llm, job.spec, rows, terms.gslice,
                                                               terms.renders, tag=job.tag("refine", f"c{ck}")))
        if not fixed:
            continue
        final.update(fixed)
        refined |= set(fixed)
        for pid in fixed:
            review.fails[pid] = qa.para_failures(job.src[pid].text, final[pid], terms.expected[pid], terms.allowed)
        review.drift.update(_drift(job, final, f"drift.refine.{ck}", list(fixed)))
        _judge(job, final, review, ck, sorted(fixed), f"judge.refine.{ck}")
    return refined


def _drift_by_para(job: _Job, review: _Review) -> dict[str, float | None]:
    """This run's drift where measured, else the base version's."""
    return {p.para_id: (review.drift[p.para_id]["drift"] if p.para_id in review.drift
                        else job.prev.get(p.para_id, {}).get("drift")) for p in job.trans}


def _gate(job: _Job, terms: _Terms, final: dict[str, str], review: _Review, drift: dict[str, float | None],
          refined: set[str], reasons: list[str]) -> tuple[str, list[str], dict]:
    """Book-level QA and gate. Returns (status, reasons, scores)."""
    ids = [p.para_id for p in job.trans]
    final_text = "\n\n".join(final.get(pid, "") for pid in ids)
    out_ids = [pid for pid in ids if final.get(pid, "").strip()]
    checks = qa.book_checks(final_text, job.spec, terms.allowed, ids, out_ids)
    gpct = qa.glossary_adherence([(job.src[pid].text, final.get(pid, "")) for pid in ids], terms.gslice)
    all_issues = [i for pid in ids for i in (review.issues.get(pid) or [])]
    words = sum(len(p.text.split()) for p in job.trans)
    mqm, counts = qa.mqm_score(all_issues, words)
    para_reasons = [f"para:{pid}:{f}" for pid in sorted(review.fails) for f in review.fails[pid]]
    status, reasons = qa.gate(job.lang, checks, gpct, mqm, counts, drift, review.unjudged, reasons + para_reasons)
    en_len = sum(len(p.text) for p in job.trans)
    scores = {"mqm": mqm, **counts, "glossary_pct": gpct,
              "drift_min": min((d for d in drift.values() if d is not None), default=None),
              "length_ratio": round(sum(len(final.get(pid, "")) for pid in ids) / max(en_len, 1), 3),
              "checks": qa.v1.to_json(checks), "unjudged": review.unjudged, "refined": sorted(refined),
              "judge_model": job.deps.llm.judge_model, "renders": terms.renders, "glossary_slice": terms.gslice}
    return status, reasons, scores


def _paragraph_rows(job: _Job, drafts: dict[str, str], postedited: dict[str, str], final: dict[str, str],
                    review: _Review, drift: dict[str, float | None], refined: set[str]) -> list[dict]:
    """One row per segment; unchanged paragraphs keep the base version's intermediate texts."""
    rows = []
    for p in job.paras:
        pid = p.para_id
        old = job.prev.get(pid, {})
        changed = pid in job.work_ids
        rows.append({
            "para_id": pid, "kind": p.kind, "source_hash": p.source_hash, "source_text": p.text,
            "sarvam_text": drafts.get(pid) if changed else old.get("sarvam_text"),
            "postedit_text": postedited.get(pid) if changed else old.get("postedit_text"),
            "final_text": final.get(pid, "") if p.translatable else "",
            "back_translation": review.drift[pid]["back_translation"] if pid in review.drift
            else old.get("back_translation"),
            "drift": drift.get(pid),
            "issues": (review.issues.get(pid) if p.translatable else []),
            "refined": pid in refined if changed else bool(old.get("refined")),
        })
    return rows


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
