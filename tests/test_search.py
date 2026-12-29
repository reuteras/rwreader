"""Tests for searching the local index and the search prompt."""

from collections.abc import Generator
from typing import Any

import pytest
from textual.app import App
from textual.widgets import Input, Static

from rwreader.index import DocumentIndex
from rwreader.ui.screens.article_list import ArticleListScreen
from rwreader.ui.screens.search import SearchScreen

_LIMIT = 10
_PYTHON_MATCHES = 2


def _doc(doc_id: str, title: str, **fields: Any) -> dict[str, Any]:
    return {"id": doc_id, "title": title, "saved_at": f"2026-01-0{doc_id}", **fields}


@pytest.fixture
def index() -> Generator[DocumentIndex, None, None]:
    """Index with a few searchable documents."""
    idx = DocumentIndex(":memory:")
    idx.upsert_many(
        [
            _doc("1", "Learning Python", author="Ann Smith"),
            _doc("2", "Åre in winter", tags=["skidåkning"], site_name="Fjäll.se"),
            _doc("3", "Snakes", summary="Not about python, 100% reptiles"),
            _doc("4", "", category="highlight", parent_id="1", summary="python"),
        ]
    )
    yield idx
    idx.close()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("python", ["1", "3"]),  # title match first although older; no highlight
        ("PYTHON smith", ["1"]),  # words in different fields
        ("python winter", []),  # every word must match
        ("åRE", ["2"]),  # non-ASCII case folding
        ("SKIDÅK", ["2"]),  # tags, stored escaped
        ("fjäll", ["2"]),
        ("100%", ["3"]),  # no wildcards
        ("%", ["3"]),
        ("u00e5", []),  # not the stored escape sequence
        ("   ", []),
    ],
)
def test_search(index: DocumentIndex, text: str, expected: list[str]) -> None:
    """Search matches every word in any field, title matches first."""
    articles, total = index.search(text, limit=_LIMIT)
    assert [a["id"] for a in articles] == expected
    assert total == len(expected)


def test_search_limit_reports_total(index: DocumentIndex) -> None:
    """The total counts matches beyond the limit."""
    articles, total = index.search("python", limit=1)
    assert [a["id"] for a in articles] == ["1"]
    assert total == _PYTHON_MATCHES


@pytest.mark.asyncio
async def test_prompt_opens_results(index: DocumentIndex) -> None:
    """Enter replaces the prompt with the matching articles."""
    app: App[None] = App()
    async with app.run_test() as pilot:
        await app.push_screen(SearchScreen(index=index))
        await pilot.press(*"python", "enter")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ArticleListScreen)
        assert [a["id"] for a in screen.articles] == ["1", "3"]
        title = screen.query_one("#category_title", Static)
        assert "Search: python (2)" in str(title.render())
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.screen_stack) == 1


@pytest.mark.asyncio
async def test_prompt_stays_open_without_matches(index: DocumentIndex) -> None:
    """No matches keeps the prompt and mentions syncing if never synced."""
    app: App[None] = App()
    async with app.run_test() as pilot:
        screen = SearchScreen(index=index)
        await app.push_screen(screen)
        await pilot.press(*"nothing", "enter")
        await pilot.pause()
        assert app.screen is screen
        status = str(screen.query_one("#search-status", Static).render())
        assert "No matches" in status
        assert "full sync" in status
        index.mark_synced()
        await pilot.press("enter")
        await pilot.pause()
        status = str(screen.query_one("#search-status", Static).render())
        assert "full sync" not in status
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.screen_stack) == 1


@pytest.mark.asyncio
async def test_prompt_accepts_shortcut_characters(index: DocumentIndex) -> None:
    """Keys that are shortcuts elsewhere are typed into the prompt."""
    app: App[None] = App()
    async with app.run_test() as pilot:
        screen = SearchScreen(index=index)
        await app.push_screen(screen)
        await pilot.press("q", "d", "question_mark", "slash")
        assert screen.query_one(Input).value == "qd?/"
