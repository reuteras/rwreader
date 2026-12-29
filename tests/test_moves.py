"""Tests for bulk moves and undo."""

from collections.abc import Generator
from typing import Any
from unittest.mock import Mock, patch

import pytest
import requests
from textual.app import App
from textual.widgets import ListView, Static

from rwreader.client import ReadwiseClient
from rwreader.index import DocumentIndex
from rwreader.ui.screens.article_list import ArticleListScreen
from rwreader.ui.screens.article_reader import ArticleReaderScreen
from rwreader.utils.moves import (
    MovedArticle,
    MoveHistory,
    get_move_history,
    move_batch,
    previous_location,
    undo_last_move,
)

_BULK_LIMIT = 50


def _response(status: int = 200, body: Any = None) -> Mock:
    response = Mock(status_code=status, headers={})
    response.json.return_value = body if body is not None else {}
    if status >= requests.codes.bad_request:
        response.raise_for_status.side_effect = requests.HTTPError(f"status {status}")
    return response


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Generator[ReadwiseClient, None, None]:
    """Client without network access."""
    monkeypatch.delenv("READWISE_TOKEN", raising=False)
    with patch("rwreader.client.ReadwiseReader") as api:
        api.return_value.URL_BASE = "https://api"
        yield ReadwiseClient(token="t", index=DocumentIndex(":memory:"))


class TestMoveArticles:
    """Tests for ReadwiseClient.move_articles."""

    def test_splits_batches_and_sends_shortlist_separately(
        self, client: ReadwiseClient
    ) -> None:
        """At most 50 per bulk request; shortlist uses the single endpoint."""
        locations = {str(n): "archive" for n in range(60)} | {"s": "shortlist"}
        with patch("rwreader.client.requests.patch", return_value=_response()) as send:
            moved, error = client.move_articles(locations)
        assert (moved, error) == (set(locations), None)
        calls = [(c.kwargs["url"], c.kwargs["json"]) for c in send.call_args_list]
        assert [url for url, _ in calls] == [
            "https://api/bulk_update/",
            "https://api/bulk_update/",
            "https://api/update/s/",
        ]
        assert len(calls[0][1]["updates"]) == _BULK_LIMIT
        assert calls[0][1]["updates"][0] == {"id": "0", "location": "archive"}
        assert calls[2][1] == {"location": "shortlist"}

    def test_partial_failure_updates_only_moved(self, client: ReadwiseClient) -> None:
        """Rejected articles are left out and keep their stored location."""
        assert client.index is not None
        client.index.upsert_many([{"id": i, "location": "new"} for i in "ab"])
        client._article_cache["a"] = {"id": "a", "location": "new"}
        body = {"results": [{"id": "a", "success": True}, {"id": "b", "error": "x"}]}
        with patch("rwreader.client.requests.patch", return_value=_response(207, body)):
            assert client.move_articles({"a": "archive", "b": "archive"}) == (
                {"a"},
                None,
            )
        assert client.index.count_by_location() == {"archive": 1, "new": 1}
        assert client._article_cache["a"]["archived"] is True

    @pytest.mark.parametrize(
        "failure", [_response(429), _response(500), requests.ConnectionError("down")]
    )
    def test_stops_at_failed_request(
        self, client: ReadwiseClient, failure: Any
    ) -> None:
        """Earlier batches count as moved; later ones are not attempted."""
        locations = {str(n): "later" for n in range(120)}
        with patch(
            "rwreader.client.requests.patch", side_effect=[_response(), failure]
        ):
            moved, error = client.move_articles(locations)
        assert moved == {str(n) for n in range(50)}
        assert error


def _items(*ids: str, previous: str = "new") -> list[MovedArticle]:
    return [
        MovedArticle(article={"id": i}, index=n, previous=previous)
        for n, i in enumerate(ids)
    ]


class TestHistory:
    """Tests for recording and undoing moves."""

    @pytest.mark.parametrize(
        ("article", "category", "expected"),
        [
            ({"location": "new"}, "inbox", "new"),
            ({"location": "later"}, "custom", "later"),
            ({}, "inbox", "new"),
            ({}, "custom", ""),
        ],
    )
    def test_previous_location(
        self, article: dict[str, str], category: str, expected: str
    ) -> None:
        """The article's location wins over the category of its list."""
        assert previous_location(article, category) == expected

    def test_failed_articles_can_be_undone_again(self) -> None:
        """After a request error only the articles not reached stay."""
        history = MoveHistory()
        history.record(_items("a", "b"), "archive", "inbox")
        client = Mock()
        client.move_articles.return_value = ({"a"}, "rate limit")
        move, error = undo_last_move(client, history)
        client.move_articles.assert_called_once_with({"a": "new", "b": "new"})
        assert move is not None
        assert [i.article_id for i in move.items] == ["a"]
        assert error == "rate limit"
        assert [i.article_id for i in history.moves[-1].items] == ["b"]

    def test_rejected_articles_are_dropped(self) -> None:
        """An article Readwise rejects doesn't block undoing earlier moves."""
        history = MoveHistory()
        history.record(_items("gone"), "archive", "inbox")
        client = Mock()
        client.move_articles.return_value = (set(), None)
        move, error = undo_last_move(client, history)
        assert move is None
        assert error
        assert undo_last_move(client, history) == (None, "Nothing to undo")

    def test_unchanged_location_is_not_recorded(self) -> None:
        """Moving to where an article already was leaves nothing to undo."""
        history = MoveHistory()
        history.record(_items("a", previous="archive"), "archive", "x")
        assert not history.moves

    def test_busy_history_refuses(self) -> None:
        """A move or undo during another one does nothing."""
        history, client = MoveHistory(), Mock()
        with history.busy:
            assert move_batch(client, history, _items("a"), "later", "inbox")[0] == (
                set()
            )
            assert undo_last_move(client, history)[0] is None
        client.move_articles.assert_not_called()


class _HostApp(App[None]):
    def __init__(self) -> None:
        super().__init__()
        self.client = Mock()
        self.client.move_articles.side_effect = lambda moves: (set(moves), None)
        self.client.move_to_archive.return_value = True
        self.client.get_article.side_effect = lambda article_id: {
            "id": article_id,
            "title": article_id,
            "content": "Body",
            "location": "new",
            "first_opened_at": "x",
        }


def _ids(screen: ArticleListScreen | ArticleReaderScreen) -> str:
    articles = (
        screen.articles
        if isinstance(screen, ArticleListScreen)
        else screen.article_list
    )
    return "".join(str(a["id"]) for a in articles)


def _list_screen() -> ArticleListScreen:
    return ArticleListScreen(
        category="custom",
        preset_articles=[{"id": i, "title": i, "location": "new"} for i in "abcd"],
    )


@pytest.mark.asyncio
async def test_bulk_move_and_undo_in_list() -> None:
    """Selected articles move together and one undo puts them all back."""
    app = _HostApp()
    async with app.run_test() as pilot:
        screen = _list_screen()
        await app.push_screen(screen)
        await pilot.press("x", "j", "x")  # a and c; x also moves down
        await pilot.pause()
        assert screen.selected == {"a", "c"}
        title = screen.query_one("#category_title", Static)
        assert "2 selected" in str(title.render())
        rows = screen.query_one(ListView).query(Static)
        assert [str(r.render()) for r in rows] == ["✓ a", "b", "✓ c", "d"]

        await pilot.press("a")
        await app.workers.wait_for_complete()
        await pilot.pause()
        app.client.move_articles.assert_called_once_with(
            {"a": "archive", "c": "archive"}
        )
        assert _ids(screen) == "bd"
        assert not screen.selected
        assert "selected" not in str(title.render())

        await pilot.press("z")
        await app.workers.wait_for_complete()
        await pilot.pause()
        app.client.move_articles.assert_called_with({"a": "new", "c": "new"})
        assert _ids(screen) == "abcd"
        assert len(screen.query_one(ListView).children) == len("abcd")


@pytest.mark.asyncio
async def test_failed_articles_stay_selected() -> None:
    """After a partly failed bulk move the rest can be moved again."""
    app = _HostApp()
    app.client.move_articles.side_effect = lambda moves: ({"a"}, "rate limit")
    async with app.run_test() as pilot:
        screen = _list_screen()
        await app.push_screen(screen)
        await pilot.press("x", "x", "a")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert _ids(screen) == "bcd"
        assert screen.selected == {"b"}


@pytest.mark.asyncio
async def test_escape_clears_selection_first() -> None:
    """Escape drops the selection, and only then leaves the list."""
    app = _HostApp()
    async with app.run_test() as pilot:
        screen = _list_screen()
        await app.push_screen(screen)
        await pilot.press("x", "escape")
        await pilot.pause()
        assert app.screen is screen
        assert not screen.selected
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is not screen


@pytest.mark.asyncio
async def test_single_moves_undo_in_reverse_order() -> None:
    """Each undo steps back one move, also when the list had become empty."""
    app = _HostApp()
    async with app.run_test() as pilot:
        screen = _list_screen()
        await app.push_screen(screen)
        for _ in "abcd":
            await pilot.press("a")
            await pilot.pause()
        assert _ids(screen) == ""
        for expected in ("d", "cd", "bcd", "abcd"):
            await pilot.press("z")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert _ids(screen) == expected


@pytest.mark.asyncio
async def test_undo_from_another_list_leaves_it_alone() -> None:
    """The move is undone, but the article isn't added to an unrelated list."""
    app = _HostApp()
    async with app.run_test() as pilot:
        await app.push_screen(_list_screen())
        await pilot.press("a")
        await pilot.pause()
        other = _list_screen()
        other.preset_articles = [{"id": "z", "title": "z", "location": "later"}]
        await app.push_screen(other)
        await pilot.press("z")
        await app.workers.wait_for_complete()
        await pilot.pause()
        app.client.move_articles.assert_called_once_with({"a": "new"})
        assert _ids(other) == "z"


@pytest.mark.asyncio
async def test_undo_in_reader_and_after_returning_to_list() -> None:
    """The reader returns to the article; the list can undo reader moves."""
    app = _HostApp()
    with patch(
        "rwreader.ui.screens.article_reader.is_readwise_cli_available",
        return_value=False,
    ):
        async with app.run_test() as pilot:
            screen = _list_screen()
            await app.push_screen(screen)
            await pilot.press("j", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            reader = app.screen
            assert isinstance(reader, ArticleReaderScreen)

            await pilot.press("a")
            await app.workers.wait_for_complete()
            assert (_ids(reader), reader.article["id"]) == ("acd", "c")
            await pilot.press("z")
            await app.workers.wait_for_complete()
            await app.workers.wait_for_complete()  # loading the article
            assert (_ids(reader), reader.article["id"]) == ("abcd", "b")

            await pilot.press("a")
            await app.workers.wait_for_complete()
            await pilot.press("escape")
            await pilot.pause()
            assert _ids(screen) == "acd"
            await pilot.press("z")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert _ids(screen) == "abcd"
            assert not get_move_history(app).moves
