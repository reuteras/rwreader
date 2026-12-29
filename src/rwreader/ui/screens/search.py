"""Search prompt for finding articles in the local index."""

import logging
import sqlite3
from typing import Any, ClassVar

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from ...index import DocumentIndex
from .article_list import ArticleListScreen

logger = logging.getLogger(__name__)

# Most results shown in one list
MAX_RESULTS = 200

_HINT = "Searches title, author, site, tags and summary. Enter: search, Esc: cancel"


class SearchScreen(ModalScreen[None]):
    """Prompt for search words and open the matches as an article list."""

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("escape", "cancel", "Cancel"),
    ]

    def __init__(self, index: DocumentIndex, **kwargs: Any) -> None:
        """Initialize the search prompt.

        Args:
            index: Local document index to search.
            **kwargs: Additional keyword arguments
        """
        super().__init__(**kwargs)
        self._index = index

    def compose(self) -> ComposeResult:
        """Create the prompt."""
        with Vertical(id="search-container"):
            yield Input(placeholder="Search your library", id="search-input")
            yield Static(_HINT, id="search-status", markup=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Run the search; keep the prompt open if nothing matches."""
        query = event.value.strip()
        if not query:
            return
        status = self.query_one("#search-status", Static)
        try:
            articles, total = self._index.search(query, limit=MAX_RESULTS)
        except sqlite3.Error as e:
            logger.error(f"Search failed: {e}")
            status.update(f"Search failed: {e}")
            return
        if not articles:
            message = f"No matches for “{query}”."
            if self._index.last_sync is None:
                message += (
                    " Only articles you have browsed are indexed; run a full"
                    " sync from the dashboard (v, then s) to search everything."
                )
            status.update(message)
            return
        shown = f"first {len(articles)} of {total}" if total > len(articles) else total
        self.app.switch_screen(
            ArticleListScreen(
                category="custom",
                preset_articles=articles,
                title=f"Search: {query} ({shown})",
            )
        )

    def action_cancel(self) -> None:
        """Close the prompt."""
        self.dismiss()
