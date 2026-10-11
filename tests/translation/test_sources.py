# backend/tests/translation/test_sources.py
import json

import pytest

from source.services.translation import sources

EXPECTED = [{"chapter": "1", "title": "What you'll learn", "content": "a"},
            {"chapter": "2", "title": "Key Idea 1 of 1: X", "content": "b"},
            {"chapter": "3", "title": "Final Summary", "content": "c"}]


@pytest.mark.parametrize("raw", [
    EXPECTED,
    list(reversed(EXPECTED)),
    json.dumps(EXPECTED),
    {"chapters": EXPECTED},
    {str(i + 1): {"title": c["title"], "content": c["content"]} for i, c in enumerate(EXPECTED)},
    [{"chapter_number": i + 1, "chapter_title": c["title"], "text": c["content"]} for i, c in enumerate(EXPECTED)],
])
def test_normalize_chapters_handles_shapes(raw):
    assert sources.normalize_chapters(raw) == EXPECTED


@pytest.mark.parametrize("raw", [None, [], {}, "null", [{"chapter": "1", "title": "t", "content": ""}]])
def test_normalize_chapters_empty_means_skip(raw):
    assert sources.normalize_chapters(raw) == []


def test_key_ideas_prefers_titles_then_falls_back_to_middle():
    assert [c["chapter"] for c in sources.key_ideas(EXPECTED)] == ["2"]
    plain = [{"chapter": str(i), "title": f"T{i}", "content": "x"} for i in range(1, 6)]
    assert [c["chapter"] for c in sources.key_ideas(plain)] == ["2", "3", "4"]


def test_slugify():
    assert sources.slugify("Man's Search for Meaning!") == "man-s-search-for-meaning"


def test_select_books_orders_with_linear_id_tiebreaker():
    from sqlalchemy.dialects import postgresql
    import asyncio

    seen = []

    class _Result:
        def scalars(self):
            return iter([])

    class _Session:
        async def execute(self, q):
            seen.append(str(q.compile(dialect=postgresql.dialect())))
            return _Result()

    asyncio.run(sources.select_books(_Session(), 3))
    order_by = seen[0].split("ORDER BY")[1]
    assert order_by.strip().endswith("summaries.linear_id")
