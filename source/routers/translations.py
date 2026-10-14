# backend/routers/translations.py — translation v2: trigger jobs and read results
import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from source.database import SessionLocal, get_session
from source.models import PipelineJob, TranslationParagraph
from source.schemas import JobStatus, TranslateRequest, TranslationOut, TranslationParagraphOut
from source.services.translation_v2 import engine, store
from source.services.translation_v2.config import CMS_JOB_MAX_USD, DEFAULT_LANGUAGES, DRIFT_MIN

router = APIRouter(prefix="/api/translations", tags=["translations"])

RUNNING_TTL = timedelta(hours=2)   # a running job older than this (from start) is treated as stuck
PENDING_TTL = timedelta(hours=6)   # a pending job never picked up within this is treated as lost
JOB_CONCURRENCY = 4                # languages of one trigger translated at once


async def _run_translate_job(job_id: int, linear_id: str, lang: str, force: bool) -> None:
    status, error = "done", None
    try:
        async with SessionLocal() as s:
            await s.execute(update(PipelineJob).where(PipelineJob.id == job_id)
                            .values(status="running", started_at=datetime.now(timezone.utc)))
            await s.commit()
        r = await engine.run(SessionLocal, engine.build_deps(CMS_JOB_MAX_USD), linear_id, lang, force=force)
        if r.status == "failed":
            status, error = "failed", "; ".join(r.reasons)
    except Exception as e:  # budget / quota / missing English
        status, error = "failed", str(e)
    async with SessionLocal() as s:
        await s.execute(update(PipelineJob).where(PipelineJob.id == job_id)
                        .values(status=status, error=error, completed_at=datetime.now(timezone.utc)))
        await s.commit()


async def _run_translate_jobs(jobs: list[tuple[int, str]], linear_id: str, force: bool) -> None:
    """One background task per trigger: run its languages concurrently, at most JOB_CONCURRENCY at a time."""
    sem = asyncio.Semaphore(JOB_CONCURRENCY)

    async def one(job_id: int, lang: str) -> None:
        async with sem:
            await _run_translate_job(job_id, linear_id, lang, force)

    await asyncio.gather(*(one(job_id, lang) for job_id, lang in jobs))


async def _paragraph_rows(s: AsyncSession, translation_id: int):
    return list((await s.execute(select(TranslationParagraph)
                                 .where(TranslationParagraph.translation_id == translation_id)
                                 .order_by(TranslationParagraph.id))).scalars())


async def _in_flight(s: AsyncSession, linear_id: str) -> set[str]:
    """Languages with a translate job already pending or running for this book (stuck rows ignored)."""
    now = datetime.now(timezone.utc)
    rows = await s.execute(select(PipelineJob.language).where(
        PipelineJob.linear_id == linear_id, PipelineJob.job_type == "translate",
        or_(and_(PipelineJob.status == "running",
                 func.coalesce(PipelineJob.started_at, PipelineJob.created_at) > now - RUNNING_TTL),
            and_(PipelineJob.status == "pending", PipelineJob.created_at > now - PENDING_TTL))))
    return set(rows.scalars())


@router.post("/{linear_id}/translate", response_model=list[JobStatus], status_code=202)
async def translate(linear_id: str, body: TranslateRequest, background_tasks: BackgroundTasks,
                    session: AsyncSession = Depends(get_session)):
    if await store.load_english(session, linear_id) is None:
        raise HTTPException(404, f"English summary {linear_id} not found")
    # serialize check+insert per book; the commit below releases the lock
    await session.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"translate:{linear_id}"})
    requested = list(dict.fromkeys(body.languages or DEFAULT_LANGUAGES))
    busy = await _in_flight(session, linear_id)
    skipped = [lang for lang in requested if lang in busy]
    todo = [lang for lang in requested if lang not in busy]
    if not todo:
        raise HTTPException(409, f"Translation already in progress for: {', '.join(skipped)}")
    jobs = []
    for lang in todo:
        job = PipelineJob(linear_id=linear_id, language=lang, job_type="translate", status="pending")
        session.add(job)
        jobs.append(job)
    await session.commit()
    for job in jobs:
        await session.refresh(job)
    background_tasks.add_task(_run_translate_jobs, [(j.id, j.language) for j in jobs], linear_id, body.force)
    return [JobStatus.model_validate(j) for j in jobs]


@router.get("/{linear_id}", response_model=list[TranslationOut])
async def list_translations(linear_id: str, session: AsyncSession = Depends(get_session)):
    await store.refresh_stale(session, linear_id)
    return [TranslationOut.model_validate(t) for t in await store.latest_all(session, linear_id)]


@router.get("/{linear_id}/{lang}/paragraphs", response_model=list[TranslationParagraphOut])
async def paragraphs(linear_id: str, lang: str, flagged: bool = False, session: AsyncSession = Depends(get_session)):
    t = await store.latest(session, linear_id, lang)
    if t is None:
        raise HTTPException(404, f"No translation for {linear_id}/{lang}")
    rows = await _paragraph_rows(session, t.id)
    if flagged:
        rows = [r for r in rows if any(i.get("severity") in ("major", "critical") for i in r.issues or [])
                or (r.drift is not None and r.drift < DRIFT_MIN)]
    return [TranslationParagraphOut.model_validate(r) for r in rows]
