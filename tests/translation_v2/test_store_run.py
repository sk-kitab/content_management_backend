import uuid

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, text

from source.database import SessionLocal
from source.models import Summary, Translation, TranslationParagraph
from source.services.translation_v2 import engine, store
from tests.translation_v2.test_engine import make  # noqa: F401  (fixture)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def book(chapters):
    async with SessionLocal() as s:
        ok = (await s.execute(text("select to_regclass('translations')"))).scalar()
        if not ok:
            pytest.skip("migration 007 not applied")
        lid = f"TEST-TV2-{uuid.uuid4().hex[:8]}"
        s.add(Summary(linear_id=lid, language="english", title="Good to Go", author="C A",
                      summary_chapters=chapters, category="Health"))
        await s.commit()
    yield lid
    async with SessionLocal() as s:
        ids = select(Translation.id).where(Translation.linear_id == lid)
        await s.execute(delete(TranslationParagraph).where(TranslationParagraph.translation_id.in_(ids)))
        await s.execute(delete(Translation).where(Translation.linear_id == lid))
        await s.execute(delete(Summary).where(Summary.linear_id == lid))
        await s.commit()


async def test_run_saves_version_paragraphs_and_summary_row(make, book):
    deps, _ = make()
    r = await engine.run(SessionLocal, deps, book, "tamil")
    assert r.status == "ready" and r.version == 1 and not r.skipped
    async with SessionLocal() as s:
        t = await store.latest(s, book, "tamil")
        paras = await store.paragraph_dicts(s, t.id)
        row = (await s.execute(select(Summary).where(Summary.linear_id == book, Summary.language == "tamil"))).scalar_one()
    assert len(paras) == 8 and row.status == "translated" and row.summary_chapters["1"]["content"]
    r2 = await engine.run(SessionLocal, deps, book, "tamil")
    assert r2.skipped


async def test_refresh_stale_and_partial_rerun(make, book):
    deps, _ = make()
    await engine.run(SessionLocal, deps, book, "tamil")
    async with SessionLocal() as s:
        en = await store.load_english(s, book)
        ch = dict(en.summary_chapters)
        ch["1"] = {**ch["1"], "content": "Sleep is the only recovery tool.\n\n---"}
        en.summary_chapters = ch
        await s.commit()
        assert await store.refresh_stale(s, book) == ["tamil"]
    deps2, post2 = make()
    r = await engine.run(SessionLocal, deps2, book, "tamil")
    assert r.version == 2 and post2.inputs("ta-IN") == ["Sleep is the only recovery tool."]


async def test_failure_records_failed_row(make, book):
    deps, _ = make()
    deps.llm.responders["postedit"] = lambda p, s: (_ for _ in ()).throw(RuntimeError("boom"))
    r = await engine.run(SessionLocal, deps, book, "tamil")
    assert r.status == "failed" and "boom" in r.reasons[0]
    async with SessionLocal() as s:
        assert (await store.latest(s, book, "tamil")).status == "failed"
        assert (await s.execute(select(Summary).where(Summary.linear_id == book, Summary.language == "tamil"))).scalar_one_or_none() is None


async def test_save_version_is_atomic(make, book):
    deps, _ = make()
    async with SessionLocal() as s:
        en = await store.load_english(s, book)
    out = engine.translate_book(deps, linear_id=book, title=en.title, author=en.author, chapters=en.summary_chapters,
                                lang="tamil", prev=None, cache=engine.WorkCache(None))
    out.paragraphs[3]["final_text"] = None          # violates NOT NULL → whole transaction must roll back
    with pytest.raises(Exception):
        async with SessionLocal() as s:
            await store.save_version(s, english=en, lang="tamil", out=out, cost_usd=0)
    async with SessionLocal() as s:
        assert await store.latest(s, book, "tamil") is None
        assert (await s.execute(select(Summary).where(Summary.linear_id == book,
                                                      Summary.language == "tamil"))).scalar_one_or_none() is None


async def test_run_refuses_to_overwrite_non_v2_summaries_row(make, book):
    async with SessionLocal() as s:
        s.add(Summary(linear_id=book, language="tamil", title="curated", author="x", status="draft",
                      final_summary="hand checked", summary_chapters={"0": {"title": "t", "content": "c"}}))
        await s.commit()
    deps, _ = make()
    r = await engine.run(SessionLocal, deps, book, "tamil")
    assert r.status == "failed" and "refusing to overwrite" in r.reasons[0]
    async with SessionLocal() as s:
        row = (await s.execute(select(Summary).where(Summary.linear_id == book,
                                                     Summary.language == "tamil"))).scalar_one()
        versions = (await s.execute(select(Translation).where(Translation.linear_id == book,
                                                              Translation.language == "tamil"))).scalars().all()
        n_paras = (await s.execute(select(TranslationParagraph).where(TranslationParagraph.translation_id.in_(
            [v.id for v in versions])))).scalars().all()
    assert row.status == "draft" and row.title == "curated" and row.final_summary == "hand checked"
    assert [v.status for v in versions] == ["failed"] and n_paras == []
