"""Tests for adding and removing tags."""

import threading
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import Mock, patch

import pytest
from textual.app import App
from textual.widgets import Input, OptionList

from rwreader.client import ReadwiseClient
from rwreader.exceptions import ReadwiseRateLimitError
from rwreader.index import DocumentIndex
from rwreader.ui.screens.article_list import ArticleListScreen
from rwreader.ui.screens.article_reader import ArticleReaderScreen
from rwreader.ui.screens.tag_edit import TagEditScreen


def _doc(doc_id: str, *tags: str) -> dict[str, Any]:
    return {
        "id": doc_id,
        "title": f"Doc {doc_id}",
        "location": "later",
        "saved_at": f"2026-01-0{doc_id}",
        "first_opened_at": "x",
        "tags": list(tags),
    }


class TestClientEditTags:
    """Tests for ReadwiseClient.edit_tags."""

    @pytest.fixture
    def client(self) -> Generator[ReadwiseClient, None, None]:
        """Client whose server has more tags than the local index."""
        client = ReadwiseClient(token="t", index=DocumentIndex(":memory:"))
        assert client.index is not None
        client.index.upsert_many([_doc("1", "old"), _doc("2"), _doc("3")])
        yield client
        client.close()

    @staticmethod
    def _patched(
        client: ReadwiseClient, server: dict[str, Any], status: int = 200
    ) -> tuple[Any, Any]:
        def get_list(params: dict[str, Any]) -> dict[str, Any]:
            tags = server.get(params["id"])
            if isinstance(tags, Exception):
                raise tags
            if tags is None:
                return {"results": []}
            return {"results": [{"tags": {t.lower(): {"name": t} for t in tags}}]}

        response = Mock(status_code=status)
        response.json.return_value = {}
        return (
            patch.object(client, "_get_list", side_effect=get_list),
            patch("rwreader.client.requests.patch", return_value=response),
        )

    def test_keeps_tags_added_elsewhere(self, client: ReadwiseClient) -> None:
        """Changes apply to the server's tags, not the outdated local ones."""
        listing, patching = self._patched(
            client, {"1": ["old", "elsewhere"], "2": ["New"]}
        )
        with listing, patching as send:
            edited, error = client.edit_tags(["1", "2"], add=["new"], remove=["old"])
        assert error is None
        assert edited == {"1": ["elsewhere", "new"], "2": ["New"]}
        # 2 has the tag in another letter case, so it isn't sent
        send.assert_called_once()
        assert send.call_args.kwargs["json"] == {
            "updates": [{"id": "1", "tags": ["elsewhere", "new"]}]
        }
        assert client.index is not None
        assert dict(client.index.tag_counts()) == {"elsewhere": 1, "new": 1, "New": 1}

    def test_removing_the_last_tag_sends_an_empty_list(
        self, client: ReadwiseClient
    ) -> None:
        """An article can end up without tags."""
        listing, patching = self._patched(client, {"1": ["old"]})
        with listing, patching as send:
            assert client.edit_tags(["1"], add=[], remove=["old"]) == ({"1": []}, None)
        assert send.call_args.kwargs["json"] == {"updates": [{"id": "1", "tags": []}]}

    def test_rate_limit_saves_the_articles_before_it(
        self, client: ReadwiseClient
    ) -> None:
        """Articles whose tags could not be read are never written."""
        listing, patching = self._patched(
            client, {"1": [], "2": ReadwiseRateLimitError(), "3": []}
        )
        with listing, patching as send:
            edited, error = client.edit_tags(["1", "2", "3"], add=["a"], remove=[])
        assert edited == {"1": ["a"]}
        assert error
        assert [u["id"] for u in send.call_args.kwargs["json"]["updates"]] == ["1"]

    def test_failed_update_changes_nothing(self, client: ReadwiseClient) -> None:
        """The index keeps its tags if the update is refused."""
        listing, patching = self._patched(client, {"1": ["old"]}, status=429)
        with listing, patching:
            edited, error = client.edit_tags(["1"], add=["a"], remove=[])
        assert edited == {}
        assert error
        assert client.index is not None
        assert client.index.tag_counts() == [("old", 1)]

    def test_missing_article_is_left_out(self, client: ReadwiseClient) -> None:
        """An article deleted elsewhere is not written."""
        listing, patching = self._patched(client, {})
        with listing, patching as send:
            assert client.edit_tags(["1"], add=["a"], remove=[]) == ({}, None)
        send.assert_not_called()


class _HostApp(App[None]):
    def __init__(self, client: Any = None) -> None:
        super().__init__()
        self.client = client


async def _wait(pilot: Any, done: Callable[[], bool]) -> None:
    for _ in range(100):
        if done():
            break
        await pilot.pause(0.02)
    assert done()
    await pilot.pause()


async def _open_prompt(app: _HostApp, pilot: Any) -> None:
    await pilot.press("T")
    await _wait(pilot, lambda: isinstance(app.screen, TagEditScreen))


def _client(edited: dict[str, list[str]], error: str | None = None) -> Mock:
    client = Mock()
    client.index = None
    client.edit_tags.return_value = (edited, error)
    return client


class TestPrompt:
    """Tests for TagEditScreen."""

    @staticmethod
    def _rows(app: _HostApp) -> list[str]:
        options = app.screen.query_one(OptionList)
        return [
            str(options.get_option_at_index(i).prompt)
            for i in range(options.option_count)
        ]

    @pytest.mark.asyncio
    async def test_toggle_create_and_save(self) -> None:
        """Mixed tags cycle through all, none and unchanged."""
        app = _HostApp()
        results: list[dict[str, bool] | None] = []
        async with app.run_test() as pilot:
            app.push_screen(
                TagEditScreen(
                    tags=["unused", "some", "every"],
                    articles=[_doc("1", "some", "every"), _doc("2", "every")],
                ),
                results.append,
            )
            await pilot.pause()
            assert self._rows(app) == ["~ some", "✓ every", "  unused"]
            for row in ("✓ some", "  some", "~ some", "✓ some"):
                await pilot.press("enter")
                await pilot.pause()
                assert self._rows(app)[0] == row
            await pilot.press("down", "enter")
            await pilot.pause()
            assert self._rows(app) == ["✓ some", "  every", "  unused"]

            await pilot.press(*"EVER")  # no exact match, so it can be created
            await pilot.pause()
            assert self._rows(app) == ["  every", "+ Create “EVER”"]
            await pilot.press("y")
            await pilot.pause()
            assert self._rows(app) == ["  every"]

            app.screen.query_one(Input).value = "[new]"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert self._rows(app)[0] == "✓ [new]"
            await pilot.press("ctrl+s")
            await pilot.pause()
        assert results == [{"some": True, "every": False, "[new]": True}]


class TestList:
    """Tests for ``T`` in the article list."""

    @pytest.mark.asyncio
    async def test_selected_articles_that_fail_stay_selected(self) -> None:
        """Only updated articles are deselected and get the new tags."""
        client = _client({"1": ["a"]}, "rate limit")
        docs = [_doc("1"), _doc("2"), _doc("3")]
        app = _HostApp(client)
        async with app.run_test() as pilot:
            screen = ArticleListScreen(category="custom", preset_articles=docs)
            app.push_screen(screen)
            await pilot.pause()
            await pilot.press("x", "x")
            await _open_prompt(app, pilot)
            await pilot.press("a", "enter", "ctrl+s")
            await _wait(pilot, lambda: screen.selected == {"2"})
            client.edit_tags.assert_called_once_with(["1", "2"], add=["a"], remove=[])
            assert [a["tags"] for a in screen.articles] == [["a"], [], []]

    @pytest.mark.asyncio
    async def test_untagged_article_leaves_filtered_list(self) -> None:
        """Removing the tag being filtered by hides the article."""
        client = _client({"1": []})
        docs = [_doc("1", "a"), _doc("2", "a")]
        app = _HostApp(client)
        async with app.run_test() as pilot:
            screen = ArticleListScreen(category="custom", preset_articles=docs)
            app.push_screen(screen)
            await pilot.pause()
            screen.tag = "a"
            await _open_prompt(app, pilot)
            await pilot.press("enter", "ctrl+s")
            await _wait(pilot, lambda: len(screen.articles) == 1)
            client.edit_tags.assert_called_once_with(["1"], add=[], remove=["a"])
            assert screen.articles[0]["id"] == "2"

    @pytest.mark.asyncio
    async def test_cancel_saves_nothing(self) -> None:
        """Escape discards the marked changes."""
        client = _client({})
        app = _HostApp(client)
        async with app.run_test() as pilot:
            app.push_screen(
                ArticleListScreen(category="custom", preset_articles=[_doc("1")])
            )
            await pilot.pause()
            await _open_prompt(app, pilot)
            await pilot.press("a", "enter", "escape")
            await app.workers.wait_for_complete()
            client.edit_tags.assert_not_called()


class TestReader:
    """Tests for ``T`` in the reader."""

    @staticmethod
    def _open(app: _HostApp, client: Mock, listed: dict[str, Any]) -> Any:
        text = "with enough text to highlight"
        body = "\n\n".join(f"Paragraph {i} {text}" for i in range(80))
        client.get_article.return_value = listed | {"content": body}
        screen = ArticleReaderScreen(
            article=listed, article_list=[listed], current_index=0, category="later"
        )
        app.push_screen(screen)
        return screen

    @pytest.mark.asyncio
    async def test_heading_is_updated_in_place(self) -> None:
        """New tags are shown without losing the reading position."""
        client = _client({"1": ["news"]})
        listed = _doc("1")
        app = _HostApp(client)
        with patch(
            "rwreader.ui.screens.article_reader.is_readwise_cli_available",
            return_value=False,
        ):
            async with app.run_test() as pilot:
                screen = self._open(app, client, listed)
                await _wait(pilot, lambda: "Paragraph 79" in screen.content_markdown)
                await pilot.pause(0.2)
                screen._cursor = 40
                paragraph = screen._paragraphs[40]
                view = screen.query_one("#article_content")
                view.scroll_to(y=60, animate=False)
                await pilot.pause()
                before = view.scroll_y
                assert before
                await _open_prompt(app, pilot)
                await pilot.press(*"news", "enter", "ctrl+s")
                await _wait(pilot, lambda: "Tags: news" in screen.content_markdown)
                await pilot.pause(0.3)
                assert listed["tags"] == ["news"]
                assert view.scroll_y == before
                assert screen._paragraphs[screen._cursor] == paragraph

    @pytest.mark.asyncio
    async def test_saving_finishes_after_leaving(self) -> None:
        """Closing the reader while saving still updates the list entry."""
        client = _client({})
        release = threading.Event()

        def edit(*_: Any, **__: Any) -> tuple[dict[str, list[str]], None]:
            release.wait(5)
            return {"1": ["a"]}, None

        client.edit_tags.side_effect = edit
        listed = _doc("1")
        app = _HostApp(client)
        async with app.run_test() as pilot:
            screen = self._open(app, client, listed)
            await _wait(pilot, lambda: "Paragraph 79" in screen.content_markdown)
            await _open_prompt(app, pilot)
            await pilot.press("a", "enter", "ctrl+s")
            await _wait(pilot, lambda: client.edit_tags.called)
            await pilot.press("escape")
            await _wait(pilot, lambda: app.screen is not screen)
            release.set()
            await _wait(pilot, lambda: listed["tags"] == ["a"])
