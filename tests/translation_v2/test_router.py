from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete
from httpx import ASGITransport, AsyncClient

from backend.main import app
from source.database import SessionLocal
from source.models import PipelineJob
from source.routers import translations

pytestmark = pytest.mark.asyncio


TEST_IDS = ("TEST-TV2-ROUTER", "TEST-TV2-INFLIGHT")


class _Ran(list):
    batches: list




@pytest.fixture(autouse=True)
async def _cleanup_jobs():
    yield
    async with SessionLocal() as s:
        await s.execute(delete(PipelineJob).where(PipelineJob.linear_id.in_(TEST_IDS)))
        await s.commit()


@pytest.fixture
def fake_store(monkeypatch):
    t = SimpleNamespace(id=1, language="tamil", version=2, status="needs_review", reasons=["mqm<90:80"],
                        scores={"mqm": 80}, cost_usd=0.5, engine_version="tv2", created_at=datetime.now(timezone.utc))
    paras = [SimpleNamespace(para_id="c1.p1", kind="body", source_text="e", final_text="t", drift=0.9,
                             issues=[{"severity": "major"}], refined=False),
             SimpleNamespace(para_id="c1.p2", kind="body", source_text="e", final_text="t", drift=0.9,
                             issues=[], refined=False)]

    async def latest_all(s, lid): return [t]
    async def refresh_stale(s, lid): return []
    async def latest(s, lid, lang, statuses=None): return t if lang == "tamil" else None
    async def load_english(s, lid): return SimpleNamespace(linear_id=lid) if lid != "MISSING" else None
    async def para_rows(s, tid): return paras
    async def in_flight(s, lid): return set()

    monkeypatch.setattr(translations.store, "latest_all", latest_all)
    monkeypatch.setattr(translations.store, "refresh_stale", refresh_stale)
    monkeypatch.setattr(translations.store, "latest", latest)
    monkeypatch.setattr(translations.store, "load_english", load_english)
    monkeypatch.setattr(translations, "_paragraph_rows", para_rows)
    monkeypatch.setattr(translations, "_in_flight", in_flight)
    ran = _Ran()

    async def fake_job(job_id, lid, lang, force):
        ran.append((lid, lang, force))
    monkeypatch.setattr(translations, "_run_translate_job", fake_job)
    batches = []
    real_batch = translations._run_translate_jobs

    async def batch(jobs, lid, force):
        batches.append([lang for _, lang in jobs])
        await real_batch(jobs, lid, force)
    monkeypatch.setattr(translations, "_run_translate_jobs", batch)
    ran.batches = batches
    return ran


async def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_get_translations(fake_store):
    async with await _client() as c:
        r = await c.get("/api/translations/SUM-X")
    assert r.status_code == 200 and r.json()[0]["status"] == "needs_review"


async def test_get_flagged_paragraphs(fake_store):
    async with await _client() as c:
        r = await c.get("/api/translations/SUM-X/tamil/paragraphs", params={"flagged": True})
    assert [p["para_id"] for p in r.json()] == ["c1.p1"]


async def test_trigger_creates_one_job_per_language(fake_store):
    async with await _client() as c:
        r = await c.post("/api/translations/TEST-TV2-ROUTER/translate", json={"languages": ["tamil", "odia"]})
    assert r.status_code == 202
    jobs = r.json()
    assert [j["language"] for j in jobs] == ["tamil", "odia"] and all(j["job_type"] == "translate" for j in jobs)
    assert fake_store == [("TEST-TV2-ROUTER", "tamil", False), ("TEST-TV2-ROUTER", "odia", False)]
    assert fake_store.batches == [["tamil", "odia"]]           # one background task per trigger


async def test_trigger_unknown_language_422(fake_store):
    async with await _client() as c:
        r = await c.post("/api/translations/SUM-X/translate", json={"languages": ["klingon"]})
    assert r.status_code == 422


async def test_trigger_hindi_422(fake_store):
    async with await _client() as c:
        r = await c.post("/api/translations/SUM-X/translate", json={"languages": ["hindi"]})
    assert r.status_code == 422 and fake_store == []


async def test_jobs_run_concurrently_with_limit(monkeypatch):
    import asyncio
    active, peak, done = [0], [0], []

    async def fake_job(job_id, lid, lang, force):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        await asyncio.sleep(0.05)
        active[0] -= 1
        done.append(lang)
    monkeypatch.setattr(translations, "_run_translate_job", fake_job)
    langs = ["marathi", "gujarati", "bengali", "odia", "tamil", "telugu"]
    await translations._run_translate_jobs(list(enumerate(langs)), "X", False)
    assert sorted(done) == sorted(langs) and peak[0] == translations.JOB_CONCURRENCY


async def test_trigger_missing_english_404(fake_store):
    async with await _client() as c:
        r = await c.post("/api/translations/MISSING/translate", json={})
    assert r.status_code == 404


async def test_trigger_skips_in_flight_languages(fake_store, monkeypatch):
    async def in_flight(s, lid): return {"tamil"}
    monkeypatch.setattr(translations, "_in_flight", in_flight)
    async with await _client() as c:
        r = await c.post("/api/translations/TEST-TV2-ROUTER/translate", json={"languages": ["tamil", "odia"]})
    assert r.status_code == 202
    assert [j["language"] for j in r.json()] == ["odia"]
    assert fake_store == [("TEST-TV2-ROUTER", "odia", False)]


async def test_trigger_all_in_flight_409(fake_store, monkeypatch):
    async def in_flight(s, lid): return {"tamil"}
    monkeypatch.setattr(translations, "_in_flight", in_flight)
    async with await _client() as c:
        r = await c.post("/api/translations/TEST-TV2-ROUTER/translate", json={"languages": ["tamil"]})
    assert r.status_code == 409 and "tamil" in r.json()["detail"]
    assert fake_store == []


async def test_in_flight_ignores_stale_rows():
    now = datetime.now(timezone.utc)
    async with SessionLocal() as s:
        s.add(PipelineJob(linear_id="TEST-TV2-INFLIGHT", language="tamil", job_type="translate",
                          status="pending", created_at=now))
        s.add(PipelineJob(linear_id="TEST-TV2-INFLIGHT", language="odia", job_type="translate",
                          status="pending", created_at=now - timedelta(hours=3)))       # pending 3h: still counts
        s.add(PipelineJob(linear_id="TEST-TV2-INFLIGHT", language="bengali", job_type="translate",
                          status="pending", created_at=now - timedelta(hours=7)))       # pending 7h: lost
        s.add(PipelineJob(linear_id="TEST-TV2-INFLIGHT", language="telugu", job_type="translate",
                          status="running", created_at=now - timedelta(hours=5),
                          started_at=now - timedelta(minutes=10)))                     # queued long, started fresh
        s.add(PipelineJob(linear_id="TEST-TV2-INFLIGHT", language="kannada", job_type="translate",
                          status="running", created_at=now - timedelta(hours=5),
                          started_at=now - timedelta(hours=3)))                        # running 3h: stuck
        s.add(PipelineJob(linear_id="TEST-TV2-INFLIGHT", language="malayalam", job_type="translate",
                          status="running", created_at=now - timedelta(hours=3)))       # no started_at, old
        await s.commit()
    async with SessionLocal() as s:
        assert await translations._in_flight(s, "TEST-TV2-INFLIGHT") == {"tamil", "odia", "telugu"}
