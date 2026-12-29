"""Tests for sorting article lists and filtering them by tag."""

from collections.abc import Generator
from typing import Any
from unittest.mock import Mock

import pytest
from textual.app import App
from textual.widgets import Input, ListView, Static

from rwreader.index import DocumentIndex
from rwreader.ui.screens.article_list import ArticleListScreen
from rwreader.ui.screens.tag_filter import TagFilterScreen


def _doc(doc_id: str, words: int, *tags: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": doc_id,
        "title": doc_id,
        "location": "archive",
        "saved_at": f"2026-01-0{doc_id}",
        "word_count": words,
        "tags": list(tags),
        "first_opened_at": "",
        **fields,
    }


_DOCS = [
    _doc("1", 300, "python"),
    _doc("2", 0, "python", "news"),
    _doc("3", 100),
    _doc("4", 200, "[news]", first_opened_at="2026-02-01"),
]


@pytest.fixture
def client() -> Generator[Mock, None, None]:
    """Client with an index and an API that returns one article."""
    mock = Mock()
    mock.index = DocumentIndex(":memory:")
    mock.index.upsert_many([*_DOCS, _doc("5", 1, "python", location="feed")])
    mock.get_archive.return_value = [_doc("9", 1)]
    mock.get_feed.return_value = []
    mock.move_to_later.return_value = True
    mock.move_articles.side_effect = lambda moves: (set(moves), None)
    yield mock
    mock.index.close()


class _HostApp(App[None]):
    def __init__(self, client: Mock) -> None:
        super().__init__()
        self.client = client


async def _settle(app: _HostApp, pilot: Any) -> None:
    await pilot.pause()
    if not isinstance(app.screen, TagFilterScreen):  # its worker waits for a choice
        await app.workers.wait_for_complete()
        await pilot.pause()


async def _press(app: _HostApp, pilot: Any, *keys: str) -> None:
    for key in keys:
        await pilot.press(key)
        await _settle(app, pilot)


async def _pick_tag(app: _HostApp, pilot: Any, *keys: str) -> None:
    await pilot.press("t")
    for _ in range(50):
        if isinstance(app.screen, TagFilterScreen):
            break
        await pilot.pause(0.02)
    assert isinstance(app.screen, TagFilterScreen)
    await pilot.press(*keys, "enter")
    await _settle(app, pilot)


def _ids(screen: ArticleListScreen) -> str:
    return "".join(str(a["id"]) for a in screen.articles)


def _title(screen: ArticleListScreen) -> str:
    return str(screen.query_one("#category_title", Static).render())


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot", [False, True])
async def test_sort_cycles_through_orders(client: Mock, snapshot: bool) -> None:
    """Unknown lengths come last; the last press restores the normal list."""
    app = _HostApp(client)
    async with app.run_test() as pilot:
        screen = (
            ArticleListScreen(category="custom", preset_articles=_DOCS)
            if snapshot
            else ArticleListScreen(category="archive")
        )
        app.push_screen(screen)
        await _settle(app, pilot)
        normal = "1234" if snapshot else "9"
        assert _ids(screen) == normal
        for order, label in (
            ("1234", "oldest first"),
            ("3412", "shortest first"),
            ("1432", "longest first"),
            (normal, ""),
        ):
            await _press(app, pilot, "S")
            assert _ids(screen) == order
            assert label in _title(screen)
        assert "first" not in _title(screen)


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot", [False, True])
async def test_filter_by_tag_and_clear(client: Mock, snapshot: bool) -> None:
    """Typing narrows the tags; "All articles" removes the filter."""
    app = _HostApp(client)
    async with app.run_test() as pilot:
        screen = (
            ArticleListScreen(category="custom", preset_articles=_DOCS)
            if snapshot
            else ArticleListScreen(category="archive")
        )
        app.push_screen(screen)
        await _settle(app, pilot)
        await _pick_tag(app, pilot, *"PYT")
        assert _ids(screen) == ("12" if snapshot else "21")
        assert "#python" in _title(screen)
        await _press(app, pilot, "S")  # combines with sorting
        assert _ids(screen) == "12"
        await _press(app, pilot, "S")
        assert _ids(screen) == "12"  # 2 has unknown length

        await _pick_tag(app, pilot)
        assert screen.tag is None
        assert _ids(screen) == "3412"


@pytest.mark.asyncio
async def test_combines_with_unread_and_moves(client: Mock) -> None:
    """Undo puts an article back only if the current filter shows it."""
    app = _HostApp(client)
    async with app.run_test() as pilot:
        screen = ArticleListScreen(category="archive")
        app.push_screen(screen)
        await _settle(app, pilot)
        await _press(app, pilot, "u", "S")
        assert _ids(screen) == "123"
        assert "oldest first - UNREAD (3 of 3)" in _title(screen)

        await _pick_tag(app, pilot, *"python")
        await _press(app, pilot, "l")
        assert _ids(screen) == "2"
        await _press(app, pilot, "z")
        assert _ids(screen) == "12"

        await _press(app, pilot, "l")
        await _pick_tag(app, pilot, *"news")
        assert _ids(screen) == "2"
        await _press(app, pilot, "z")
        assert _ids(screen) == "2"


@pytest.mark.asyncio
async def test_snapshot_undo_of_hidden_article(client: Mock) -> None:
    """An article restored while hidden appears once the filter is removed."""
    app = _HostApp(client)
    async with app.run_test() as pilot:
        screen = ArticleListScreen(category="custom", preset_articles=_DOCS)
        app.push_screen(screen)
        await _settle(app, pilot)
        await _press(app, pilot, "l")
        assert _ids(screen) == "234"
        await _pick_tag(app, pilot, *"[news]")
        assert _ids(screen) == "4"
        await _press(app, pilot, "z")
        assert _ids(screen) == "4"
        await _pick_tag(app, pilot)
        assert _ids(screen) == "1234"


@pytest.mark.asyncio
async def test_feed_stays_unread_only(client: Mock) -> None:
    """Sorting the feed lists its unread articles from the index."""
    client.index.upsert_many([_doc("6", 1, location="feed", first_opened_at="x")])
    app = _HostApp(client)
    async with app.run_test() as pilot:
        screen = ArticleListScreen(category="feed")
        app.push_screen(screen)
        await _settle(app, pilot)
        await _press(app, pilot, "S")
        assert _ids(screen) == "5"
        await _press(app, pilot, "comma")
        client.get_feed.assert_called_with(refresh=True)


@pytest.mark.asyncio
async def test_sorting_while_loading_wins(client: Mock) -> None:
    """A slow API response doesn't replace the sorted list."""

    def respond(**_: object) -> list[dict[str, Any]]:
        screen.sort = 1  # as if S was pressed during the request
        return [_doc("9", 1)]

    client.get_archive.side_effect = respond
    app = _HostApp(client)
    async with app.run_test() as pilot:
        screen = ArticleListScreen(category="archive")
        app.push_screen(screen)
        await _settle(app, pilot)
        assert _ids(screen) == "1234"


@pytest.mark.asyncio
async def test_needs_index_for_categories(client: Mock) -> None:
    """Without an index the normal list stays."""
    app = _HostApp(client)
    index, client.index = client.index, None
    async with app.run_test() as pilot:
        screen = ArticleListScreen(category="archive")
        app.push_screen(screen)
        await _settle(app, pilot)
        await _press(app, pilot, "S", "t")
        assert app.screen is screen
        assert _ids(screen) == "9"
    client.index = index


@pytest.mark.asyncio
async def test_tag_prompt_keys(client: Mock) -> None:
    """Arrows move the choice, no match does nothing and Escape cancels."""
    app = _HostApp(client)
    results: list[str | None] = []
    async with app.run_test() as pilot:
        prompt = TagFilterScreen(tags=[("a", 2), ("b", 1)], filtered=False)
        app.push_screen(prompt, results.append)
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
        assert results == ["b"]

        prompt = TagFilterScreen(tags=[("a", 2)], filtered=False)
        app.push_screen(prompt, results.append)
        await pilot.pause()
        await pilot.press("x", "enter")
        await pilot.pause()
        assert app.screen is prompt
        assert prompt.query_one(Input).value == "x"
        await pilot.press("escape")
        await pilot.pause()
        assert results == ["b", None]
        assert not app.query(ListView)
