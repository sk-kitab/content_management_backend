"""All Neon reads/writes for translation v2."""
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from source.models import Summary, Translation, TranslationParagraph
from source.services.translation_v2 import segment
from source.services.translation_v2.config import ENGINE_VERSION

DONE = ("ready", "needs_review")          # a usable translation
SUCCESS = DONE + ("stale",)
PARA_FIELDS = ("para_id", "kind", "source_hash", "source_text", "sarvam_text", "postedit_text", "final_text",
               "back_translation", "drift", "issues", "refined")


def is_current(t: Translation | None, english_hash: str) -> bool:
    """t is a usable translation of the English as it is now."""
    return t is not None and t.status in DONE and t.source_hash == english_hash


async def load_english(s: AsyncSession, linear_id: str) -> Summary | None:
    return (await s.execute(select(Summary).where(Summary.linear_id == linear_id,
                                                  Summary.language == "english"))).scalar_one_or_none()


async def latest(s: AsyncSession, linear_id: str, lang: str, statuses=None) -> Translation | None:
    q = select(Translation).where(Translation.linear_id == linear_id, Translation.language == lang)
    if statuses:
        q = q.where(Translation.status.in_(statuses))
    return (await s.execute(q.order_by(Translation.version.desc()).limit(1))).scalar_one_or_none()


async def latest_all(s: AsyncSession, linear_id: str) -> list[Translation]:
    sub = (select(Translation.language, func.max(Translation.version).label("v"))
           .where(Translation.linear_id == linear_id).group_by(Translation.language).subquery())
    q = select(Translation).join(sub, (Translation.language == sub.c.language) & (Translation.version == sub.c.v)) \
        .where(Translation.linear_id == linear_id).order_by(Translation.language)
    return list((await s.execute(q)).scalars())


async def paragraph_dicts(s: AsyncSession, translation_id: int) -> dict[str, dict]:
    rows = (await s.execute(select(TranslationParagraph)
                            .where(TranslationParagraph.translation_id == translation_id))).scalars()
    return {r.para_id: {f: getattr(r, f) for f in PARA_FIELDS} for r in rows}


async def _next_version(s: AsyncSession, linear_id: str, lang: str) -> int:
    v = (await s.execute(select(func.max(Translation.version))
                         .where(Translation.linear_id == linear_id, Translation.language == lang))).scalar()
    return (v or 0) + 1


async def save_version(s: AsyncSession, *, english: Summary, lang: str, out, cost_usd: float) -> Translation:
    """One transaction: translations row + all paragraphs + upsert of the summaries row for this language."""
    row = (await s.execute(select(Summary).where(Summary.linear_id == english.linear_id,
                                                 Summary.language == lang))).scalar_one_or_none()
    if row is not None and row.status != "translated":
        # curated / v1 rows (e.g. the hand-checked Hindi set) are never overwritten by v2
        raise ValueError(f"refusing to overwrite non-v2 summaries row {english.linear_id}/{lang} "
                         f"(status={row.status!r})")
    now = datetime.now(timezone.utc)
    t = Translation(linear_id=english.linear_id, language=lang,
                    version=await _next_version(s, english.linear_id, lang), status=out.status,
                    reasons=out.reasons, source_hash=out.source_hash, engine_version=ENGINE_VERSION,
                    scores=out.scores, cost_usd=round(cost_usd, 4), completed_at=now)
    s.add(t)
    await s.flush()
    s.add_all(TranslationParagraph(translation_id=t.id, **{f: p[f] for f in PARA_FIELDS}) for p in out.paragraphs)
    if row is None:
        row = Summary(linear_id=english.linear_id, language=lang)
        s.add(row)
    row.title = out.title
    row.author = out.author
    row.category = english.category
    row.book_path = english.book_path
    row.summary_chapters = out.summary_chapters
    row.final_summary = segment.to_markdown(out.summary_chapters)
    row.status = "translated"
    row.average_rating = english.average_rating
    row.rating_count = english.rating_count
    row.review_count = english.review_count
    await s.commit()
    return t


async def save_failed(s: AsyncSession, *, linear_id: str, lang: str, source_hash: str, reason: str,
                      cost_usd: float) -> Translation:
    t = Translation(linear_id=linear_id, language=lang, version=await _next_version(s, linear_id, lang),
                    status="failed", reasons=[reason], source_hash=source_hash, engine_version=ENGINE_VERSION,
                    scores=None, cost_usd=round(cost_usd, 4), completed_at=datetime.now(timezone.utc))
    s.add(t)
    await s.commit()
    return t


async def refresh_stale(s: AsyncSession, linear_id: str) -> list[str]:
    en = await load_english(s, linear_id)
    if en is None or not en.summary_chapters:
        return []
    h = segment.english_hash(en.summary_chapters)
    marked = []
    for t in await latest_all(s, linear_id):
        if t.status in DONE and t.source_hash != h:
            t.status = "stale"
            marked.append(t.language)
    if marked:
        await s.commit()
    return marked
