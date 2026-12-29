"""Article list screen for a category."""

import asyncio
import logging
import webbrowser
from typing import Any, ClassVar

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Footer, Header, ListItem, ListView, Static

from ...utils.moves import (
    MovedArticle,
    get_move_history,
    move_batch,
    previous_location,
    restore_to_list,
    undo_last_move,
    undo_message,
)
from ...utils.ui_helpers import (
    move_article_to_destination,
    safe_get_article_display_title,
    safe_set_text_style,
    set_article_seen,
)

logger = logging.getLogger(__name__)

# Index location names for the categories that support the unread-only view.
# Feed is always unread-only and "custom" is a dashboard snapshot.
_INDEX_LOCATIONS: dict[str, str] = {
    "inbox": "new",
    "later": "later",
    "shortlist": "shortlist",
    "archive": "archive",
}

# Rows read from the index per page in the unread-only view
UNREAD_PAGE_SIZE = 100


class ArticleListScreen(Screen):
    """Screen showing articles in a category."""

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("enter", "select_article", "Read"),
        Binding("a", "archive_article", "Archive"),
        Binding("l", "later_article", "Later"),
        Binding("i", "inbox_article", "Inbox"),
        Binding("s", "shortlist_article", "Shortlist"),
        Binding("x", "toggle_selected", "Select"),
        Binding("z", "undo", "Undo move"),
        Binding("D", "delete_article", "Delete"),
        Binding("U", "toggle_seen", "Read/Unread"),
        Binding("o", "open_browser", "Open in browser"),
        Binding("O", "open_source_browser", "Open source URL"),
        Binding("comma", "refresh", "Refresh"),
        Binding("escape", "back", "Back"),
        Binding("backspace", "back", "Back", show=False),
        Binding("h", "help", "Help"),
        Binding("space", "load_more", "Load more"),
        Binding("u", "toggle_unread", "Unread only"),
    ]

    def __init__(
        self,
        category: str,
        preset_articles: list[dict[str, Any]] | None = None,
        title: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize the article list screen.

        Args:
            category: Category name (inbox, later, shortlist, feed, archive),
                or "custom" for a snapshot list from the dashboard or a search.
            preset_articles: When given, the list is populated from this
                snapshot instead of fetching from the API. Used by search and
                the dashboard's drill-down views (aging bucket, source, tag).
                A preset list does not support refresh or load-more, and
                any successful move always removes the item from view.
            title: Heading override; defaults to ``category`` upper-cased.
            **kwargs: Additional keyword arguments
        """
        super().__init__(**kwargs)
        self.category = category
        self.preset_articles = preset_articles
        self.title_override = title
        self.articles: list[dict[str, Any]] = []
        self.current_index = 0
        self.initial_page_size = 20
        self.is_refreshing = False
        self.refresh_animation_step = 0
        # Unread-only view: read from the local index (whole library) instead
        # of the API, which for archive only covers recent documents.
        self.unread_only = False
        self.unread_limit = UNREAD_PAGE_SIZE
        self.unread_total = 0
        # IDs of articles picked with x, to be moved together
        self.selected: set[str] = set()
        # Moves from a category can be undone into any list of that category,
        # but a snapshot list is only equal to itself
        self.view: object = category if preset_articles is None else object()

    def _title_text(self) -> str:
        """Return the heading text for the current mode."""
        text = self.title_override or self.category.upper()
        if self.unread_only:
            text += f" - UNREAD ({len(self.articles)} of {self.unread_total})"
        if self.selected:
            text += f" - {len(self.selected)} selected"
        return text

    def _update_title(self) -> None:
        """Show the current heading, unless the refresh animation owns it."""
        if not self.is_refreshing:
            self.query_one("#category_title", Static).update(self._title_text())

    def _row_text(self, article: dict[str, Any]) -> str:
        """Return the text of an article's row, marked if it is selected."""
        mark = "✓ " if str(article.get("id")) in self.selected else ""
        return mark + safe_get_article_display_title(article=article)

    def compose(self) -> ComposeResult:
        """Create the article list UI."""
        yield Header(show_clock=True)
        yield Static(self._title_text(), id="category_title")
        yield ListView(id="article_list")
        yield Footer()

    async def on_mount(self) -> None:
        """Load articles when screen mounts."""
        if self.preset_articles is not None:
            self.articles = list(self.preset_articles)
            self.populate_list()
        else:
            self.load_articles()

    async def on_resume(self) -> None:
        """Refresh articles when screen resumes (e.g., after returning from reader)."""
        if self.preset_articles is not None:
            # A snapshot list from the dashboard; re-populate without re-querying
            # so opened articles still show, but skip the API refresh.
            self.populate_list()
            return
        logger.debug(f"ArticleListScreen resumed, refreshing {self.category} articles")
        logger.debug(f"Current articles count: {len(self.articles)}")
        # Clear cache and trigger a background refresh to sync with server
        if hasattr(self.app, "client"):
            self.app.client.clear_cache()
        self.load_articles(load_more=False, from_refresh=False, use_retry=False)

    def on_show(self) -> None:
        """Called when screen becomes visible."""
        logger.debug(f"ArticleListScreen shown, refreshing {self.category} articles")
        # on_show is called before on_resume, so we don't need to reload here
        # Just repopulate with current data
        if len(self.articles) > 0:
            self.populate_list()

    def _update_refresh_animation(self) -> None:
        """Update the title with refresh animation."""
        if not self.is_refreshing:
            return

        # Create animated dots
        dots = "." * (self.refresh_animation_step % 4)
        title_text = f"{self._title_text()} - Refreshing{dots}"

        # Update the title
        title = self.query_one("#category_title", Static)
        title.update(title_text)

        # Increment animation step
        self.refresh_animation_step += 1

        # Schedule next animation frame
        if self.is_refreshing:
            self.set_timer(0.3, self._update_refresh_animation)

    def _start_refresh_animation(self) -> None:
        """Start the refresh animation."""
        self.is_refreshing = True
        self.refresh_animation_step = 0
        self._update_refresh_animation()

    def _stop_refresh_animation(self) -> None:
        """Stop the refresh animation and restore title."""
        self.is_refreshing = False
        title = self.query_one("#category_title", Static)
        title.update(self._title_text())

    @work(exclusive=False, thread=True)
    async def load_articles(  # noqa: PLR0912
        self,
        load_more: bool = False,
        from_refresh: bool = False,
        use_retry: bool = False,
    ) -> None:
        """Load articles from API.

        Args:
            load_more: If True, load more articles beyond initial page
            from_refresh: If True, this is a user-initiated refresh
            use_retry: If True, use retry polling to handle server-side caching
        """
        # Start refresh animation if this is a refresh action (must be called from main thread)
        if from_refresh:
            self.app.call_from_thread(self._start_refresh_animation)

        if not hasattr(self.app, "client"):
            logger.error("No client available")
            self.app.call_from_thread(
                self.notify, "API client not initialized", severity="error"
            )
            if from_refresh:
                self.app.call_from_thread(self._stop_refresh_animation)
            return

        if self.unread_only:
            self._load_unread_from_index(sync=from_refresh)
            return

        try:
            # Show loading message
            if not load_more:
                self.app.call_from_thread(
                    self.notify, f"Loading {self.category} articles...", title="Loading"
                )

            client = self.app.client

            # Get articles for the selected category
            # Use retry polling when requested to handle server-side caching
            # These calls are synchronous but run in worker thread thanks to @work(thread=True)
            limit = self.initial_page_size if not load_more else None

            if use_retry and not load_more:
                # Use retry polling to get accurate counts after moves
                logger.info(f"Using retry polling to fetch {self.category} articles")
                if self.category == "inbox":
                    self.articles = client.get_inbox_with_retry(limit=limit)
                elif self.category == "feed":
                    all_feed = client.get_feed_with_retry(limit=limit)
                    self.articles = [
                        article
                        for article in all_feed
                        if article.get("first_opened_at") == ""
                    ]
                elif self.category == "later":
                    self.articles = client.get_later_with_retry(limit=limit)
                elif self.category == "shortlist":
                    self.articles = client.get_shortlist_with_retry(limit=limit)
                elif self.category == "archive":
                    # Archive doesn't have a retry method yet, use regular
                    self.articles = client.get_archive(refresh=True, limit=limit)
            # Use regular fetch
            elif self.category == "inbox":
                self.articles = client.get_inbox(
                    refresh=not load_more,
                    limit=limit,
                )
            elif self.category == "feed":
                # Only show unread articles in feed
                all_feed = client.get_feed(
                    refresh=not load_more,
                    limit=limit,
                )
                self.articles = [
                    article
                    for article in all_feed
                    if article.get("first_opened_at") == ""
                ]
            elif self.category == "later":
                self.articles = client.get_later(
                    refresh=not load_more,
                    limit=limit,
                )
            elif self.category == "shortlist":
                self.articles = client.get_shortlist(
                    refresh=not load_more,
                    limit=limit,
                )
            elif self.category == "archive":
                self.articles = client.get_archive(
                    refresh=not load_more,
                    limit=limit,
                )

            # Populate the list (must be called from main thread)
            self.app.call_from_thread(self.populate_list)

            if not load_more:
                self.app.call_from_thread(
                    self.notify,
                    f"Loaded {len(self.articles)} articles",
                    title=self.category.capitalize(),
                )

        except Exception as e:  # noqa: BLE001 - keep the TUI running
            logger.error(f"Error loading articles: {e}")
            self.app.call_from_thread(
                self.notify, f"Error loading articles: {e}", severity="error"
            )
        finally:
            # Stop refresh animation (must be called from main thread)
            if from_refresh:
                self.app.call_from_thread(self._stop_refresh_animation)

    def _load_unread_from_index(self, sync: bool) -> None:
        """Load never-opened documents for this category from the local index.

        Runs in the ``load_articles`` worker thread.

        Args:
            sync: Fetch the category from the API first so recent changes
                reach the index before it is queried. Set for a user refresh,
                which also owns the refresh animation.
        """
        client = getattr(self.app, "client")  # noqa: B009 - App has no typed client
        try:
            if sync:
                fetchers = {
                    "inbox": client.get_inbox,
                    "later": client.get_later,
                    "shortlist": client.get_shortlist,
                    "archive": client.get_archive,
                }
                fetchers[self.category](refresh=True)
            location = _INDEX_LOCATIONS[self.category]
            index = client.index
            counts = index.count_by_location(unread_only=True)
            self.unread_total = counts.get(location, 0)
            self.articles = index.query(
                location=location, unread_only=True, limit=self.unread_limit
            )
            self.app.call_from_thread(self.populate_list)
        except Exception as e:  # noqa: BLE001 - keep the TUI running
            logger.error(f"Error loading unread articles: {e}")
            self.app.call_from_thread(
                self.notify, f"Error loading articles: {e}", severity="error"
            )
        finally:
            if sync:
                self.app.call_from_thread(self._stop_refresh_animation)

    def _verify_articles(self) -> None:
        """Background verification of article list after initial load."""
        logger.debug(f"Running background verification of {self.category} articles")
        # Load again to check if list has changed (server-side cache may have cleared)
        self.load_articles(load_more=False, from_refresh=False, use_retry=False)

    def populate_list(
        self, keep_cursor: bool | None = None, cursor: int | None = None
    ) -> None:
        """Populate ListView with articles.

        Args:
            keep_cursor: Keep the highlighted position instead of jumping to the
                top. Defaults to on in the unread-only view, which is long and
                paged, so loading more or returning from the reader keeps place.
            cursor: Highlight this position instead.
        """
        logger.debug(f"populate_list called with {len(self.articles)} articles")
        list_view = self.query_one("#article_list", ListView)
        if keep_cursor is None:
            keep_cursor = self.unread_only
        if cursor is None:
            cursor = (list_view.index or 0) if keep_cursor else 0

        # Remove all existing items explicitly to avoid duplicate IDs
        for child in list(list_view.children):
            child.remove()

        list_view.clear()
        self.selected &= {str(article.get("id")) for article in self.articles}

        for article in self.articles:
            display_title = self._row_text(article)
            logger.debug(f"Adding article to list: {display_title[:50]}")

            # Create list item - Don't set explicit ID to avoid duplicate ID issues
            # Let Textual auto-generate IDs
            list_item = ListItem(Static(display_title, markup=False))
            # Store article ID in data for reference
            list_item.data = {"article_id": str(article.get("id"))}  # type: ignore[attr-defined]

            # Style based on read status
            is_read = article.get("read", False) or article.get("state") == "finished"
            safe_set_text_style(item=list_item, style="none" if is_read else "bold")

            list_view.append(list_item)

        # Focus the list and select the requested item
        list_view.focus()
        if len(list_view.children) > 0:
            list_view.index = min(max(cursor, 0), len(list_view.children) - 1)
        self._update_title()

    def action_cursor_down(self) -> None:
        """Move cursor down."""
        list_view = self.query_one(ListView)
        list_view.action_cursor_down()

    def action_cursor_up(self) -> None:
        """Move cursor up."""
        list_view = self.query_one(ListView)
        list_view.action_cursor_up()

    def _on_reader_dismissed(self, result: dict | None) -> None:
        """Handle result from ArticleReaderScreen dismiss, updating article list immediately."""
        if result and "articles" in result:
            self.articles = result["articles"]
            self.populate_list()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Handle ListView item selection (Enter key)."""
        # Get the index of the selected item
        list_view = self.query_one(ListView)
        if list_view.index is not None:
            self.current_index = list_view.index
            if 0 <= self.current_index < len(self.articles):
                article = self.articles[self.current_index]

                # Import ArticleReaderScreen
                from .article_reader import ArticleReaderScreen  # noqa: PLC0415

                # Pass a copy of article_list to avoid mutable shared state
                self.app.push_screen(
                    ArticleReaderScreen(
                        article=article,
                        article_list=list(self.articles),
                        current_index=self.current_index,
                        category=self.category,
                        view=self.view,
                    ),
                    self._on_reader_dismissed,
                )

    async def action_select_article(self) -> None:
        """Select article and push reader screen (fallback)."""
        list_view = self.query_one(ListView)
        if list_view.highlighted_child and list_view.index is not None:
            # Get highlighted index
            self.current_index = list_view.index
            if 0 <= self.current_index < len(self.articles):
                article = self.articles[self.current_index]

                # Import ArticleReaderScreen
                from .article_reader import ArticleReaderScreen  # noqa: PLC0415

                # Pass a copy of article_list to avoid mutable shared state
                self.app.push_screen(
                    ArticleReaderScreen(
                        article=article,
                        article_list=list(self.articles),
                        current_index=self.current_index,
                        category=self.category,
                        view=self.view,
                    ),
                    self._on_reader_dismissed,
                )

    async def action_archive_article(self) -> None:
        """Archive the highlighted article."""
        await self._move_article("archive")

    async def action_later_article(self) -> None:
        """Move article to Later."""
        await self._move_article("later")

    async def action_inbox_article(self) -> None:
        """Move article to Inbox."""
        await self._move_article("inbox")

    async def action_shortlist_article(self) -> None:
        """Move article to Shortlist."""
        await self._move_article("shortlist")

    async def _move_article(self, destination: str) -> None:
        """Move the selected articles, or else the highlighted one.

        Args:
            destination: Target location (inbox, later, shortlist, archive)
        """
        if self.selected:
            self._move_selected(destination)
            return

        list_view = self.query_one(ListView)
        if not list_view.highlighted_child or list_view.index is None:
            self.notify("No article selected", severity="warning")
            return

        index = list_view.index
        if not (0 <= index < len(self.articles)):
            return

        article = self.articles[index]
        article_id = str(article.get("id"))

        if not hasattr(self.app, "client"):
            self.notify("API client not available", severity="error")
            return

        client = self.app.client
        success, message = move_article_to_destination(
            client=client, article_id=article_id, destination=destination
        )

        if success:
            self.notify(message, title="Success")
            if self.category != destination:
                get_move_history(self.app).record(
                    [self._moved(article, index)], destination, self.view
                )
                self.articles.pop(index)
                self.populate_list()
        else:
            self.notify(message, severity="error")

    def _moved(self, article: dict[str, Any], index: int) -> MovedArticle:
        """Describe a listed article for the move history."""
        return MovedArticle(
            article=article,
            index=index,
            previous=previous_location(article, self.category),
        )

    @work(group="move")
    async def _move_selected(self, destination: str) -> None:
        """Move every selected article; those that fail stay selected."""
        if self.category == destination:
            self.notify(f"Already in {destination.capitalize()}", title="Move")
            return
        client = getattr(self.app, "client", None)
        if client is None:
            self.notify("API client not available", severity="error")
            return
        items = [
            self._moved(article, index)
            for index, article in enumerate(self.articles)
            if str(article.get("id")) in self.selected
        ]
        self.notify(f"Moving {len(items)} articles...", title="Move")
        history = get_move_history(self.app)
        try:
            moved, error = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: move_batch(client, history, items, destination, self.view),
            )
        except Exception as e:  # noqa: BLE001 - keep the TUI running
            logger.error(f"Error moving articles: {e}")
            self.notify(f"Error: {e}", severity="error")
            return
        # By ID, since the list may have changed in the meantime
        self.articles = [a for a in self.articles if str(a.get("id")) not in moved]
        self.populate_list(keep_cursor=True)
        if error:
            self.notify(
                f"Moved {len(moved)} of {len(items)}: {error}", severity="error"
            )
        else:
            self.notify(
                f"Moved {len(moved)} to {destination.capitalize()}. Press z to undo",
                title="Success",
            )

    @work(group="move")
    async def action_undo(self) -> None:
        """Undo the latest move and show its articles again if they were here."""
        client = getattr(self.app, "client", None)
        if client is None:
            self.notify("API client not available", severity="error")
            return
        history = get_move_history(self.app)
        try:
            move, error = await asyncio.get_running_loop().run_in_executor(
                None, lambda: undo_last_move(client, history)
            )
        except Exception as e:  # noqa: BLE001 - keep the TUI running
            logger.error(f"Error undoing move: {e}")
            move, error = None, f"Error: {e}"
        if move is not None:
            if move.view == self.view:
                position = restore_to_list(self.articles, move)
                if position is not None:
                    self.populate_list(cursor=position)
            self.notify(undo_message(move), title="Undo")
        if error:
            self.notify(error, title="Undo", severity="warning")

    def action_toggle_selected(self) -> None:
        """Select or deselect the highlighted article and go to the next."""
        list_view = self.query_one(ListView)
        index = list_view.index
        if index is None or not (0 <= index < len(self.articles)):
            return
        article = self.articles[index]
        self.selected ^= {str(article.get("id"))}
        if list_view.highlighted_child is not None:
            row = list_view.highlighted_child.query_one(Static)
            row.update(self._row_text(article))
        self._update_title()
        list_view.action_cursor_down()

    def action_toggle_seen(self) -> None:
        """Toggle the highlighted article between read (seen) and unread."""
        list_view = self.query_one(ListView)
        index = list_view.index
        if index is None or not (0 <= index < len(self.articles)):
            self.notify("No article selected", severity="warning")
            return
        if not hasattr(self.app, "client"):
            self.notify("API client not available", severity="error")
            return
        article = self.articles[index]
        seen = not article.get("first_opened_at")
        success, message = set_article_seen(
            client=self.app.client, article=article, seen=seen
        )
        if not success:
            self.notify(message, severity="error")
            return
        self.notify(message, title="Success")
        # Lists that only show unread articles drop it once it is read
        if seen and (self.unread_only or self.category == "feed"):
            self.articles.pop(index)
            self.unread_total = max(self.unread_total - 1, 0)
            self.populate_list(keep_cursor=True)

    @work
    async def action_delete_article(self) -> None:
        """Delete article (with confirmation)."""
        list_view = self.query_one(ListView)
        if not list_view.highlighted_child or list_view.index is None:
            self.notify("No article selected", severity="warning")
            return

        index = list_view.index
        if not (0 <= index < len(self.articles)):
            return

        article = self.articles[index]
        article_id = str(article.get("id"))
        article_title = article.get("title", "Unknown article")

        # Push confirmation dialog
        from .confirm import DeleteArticleScreen  # noqa: PLC0415

        result = await self.app.push_screen_wait(
            DeleteArticleScreen(article_id=article_id, article_title=article_title)
        )

        # Check if confirmed
        if result and result.get("confirmed"):
            try:
                if hasattr(self.app, "client"):
                    client = self.app.client
                    client.delete_article(article_id=article_id)
                    self.notify("Article deleted", title="Success")
                    # Remove from list
                    self.articles.pop(index)
                    self.populate_list()
            except Exception as e:  # noqa: BLE001 - keep the TUI running
                logger.error(f"Error deleting article: {e}")
                self.notify(f"Error: {e}", severity="error")

    async def action_open_browser(self) -> None:
        """Open the highlighted article in browser."""
        list_view = self.query_one(ListView)
        if not list_view.highlighted_child or list_view.index is None:
            self.notify("No article selected", severity="warning")
            return

        index = list_view.index
        if not (0 <= index < len(self.articles)):
            return

        article = self.articles[index]
        url = article.get("url")

        if url:
            try:
                webbrowser.open(url)
                self.notify("Opening in browser", title="Browser")
            except (webbrowser.Error, OSError) as e:
                logger.error(f"Error opening browser: {e}")
                self.notify(f"Error: {e}", severity="error")
        else:
            self.notify("No URL available", severity="warning")

    async def action_open_source_browser(self) -> None:
        """Open the original source URL of the highlighted article in browser."""
        list_view = self.query_one(ListView)
        if not list_view.highlighted_child or list_view.index is None:
            self.notify("No article selected", severity="warning")
            return

        index = list_view.index
        if not (0 <= index < len(self.articles)):
            return

        article = self.articles[index]
        url = article.get("source_url")

        if url:
            try:
                webbrowser.open(url)
                self.notify("Opening source URL in browser", title="Browser")
            except (webbrowser.Error, OSError) as e:
                logger.error(f"Error opening browser: {e}")
                self.notify(f"Error: {e}", severity="error")
        else:
            self.notify("No source URL available", severity="warning")

    def action_refresh(self) -> None:
        """Refresh articles."""
        if self.preset_articles is not None:
            self.notify(
                "Snapshot view — repeat the search or reopen it to refresh",
                title="Refresh",
            )
            return
        if hasattr(self.app, "client"):
            self.app.client.clear_cache()
        self.load_articles(load_more=False, from_refresh=True)

    def action_load_more(self) -> None:
        """Load more articles."""
        if self.preset_articles is not None:
            self.notify("Not applicable in this view", title="Load more")
            return
        if self.unread_only:
            if len(self.articles) >= self.unread_total:
                self.notify("All unread articles loaded", title="Load more")
                return
            self.unread_limit += UNREAD_PAGE_SIZE
        self.load_articles(load_more=True)

    def action_toggle_unread(self) -> None:
        """Toggle showing only never-opened articles, read from the local index."""
        if self.preset_articles is not None or self.category not in _INDEX_LOCATIONS:
            message = (
                "Feed already shows unread articles only"
                if self.category == "feed"
                else "Not applicable in this view"
            )
            self.notify(message, title="Unread only")
            return
        client = getattr(self.app, "client", None)
        if getattr(client, "index", None) is None:
            self.notify(
                "Unread-only view needs the local index (index_enabled = true)",
                severity="warning",
            )
            return
        self.unread_only = not self.unread_only
        self.unread_limit = UNREAD_PAGE_SIZE
        self.query_one("#article_list", ListView).index = 0
        self.query_one("#category_title", Static).update(self._title_text())
        self.load_articles(load_more=False)

    def action_back(self) -> None:
        """Clear the selection, or go back with the current article count."""
        if self.selected:
            self.selected.clear()
            self.populate_list(keep_cursor=True)
            return
        if self.unread_only:
            # The unread list is not the category total; leave the count alone.
            self.dismiss({"category": self.category})
            return
        self.dismiss({"category": self.category, "count": len(self.articles)})

    def action_help(self) -> None:
        """Show help screen."""
        from .help import HelpScreen  # noqa: PLC0415

        self.app.push_screen(HelpScreen())
