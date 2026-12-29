"""Moving articles in bulk and undoing moves."""

import logging
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any

from ..client import LOCATIONS

logger: logging.Logger = logging.getLogger(name=__name__)

# Moves that can be undone, oldest forgotten first
MAX_HISTORY = 50

_BUSY = "Still working on the previous move"


@dataclass
class MovedArticle:
    """An article that was moved out of a list."""

    article: dict[str, Any]
    index: int  # position in the list it was moved from
    previous: str  # location before the move, as named by the API

    @property
    def article_id(self) -> str:
        """The article's ID."""
        return str(self.article.get("id"))


@dataclass
class Move:
    """One move, of one or more articles, that can be undone."""

    items: list[MovedArticle]
    view: object  # identifies the list the articles were moved from


class MoveHistory:
    """The moves made in this session, for undoing them latest first."""

    def __init__(self) -> None:
        """Start with an empty history."""
        self.moves: deque[Move] = deque(maxlen=MAX_HISTORY)
        # Held while a bulk move or an undo is talking to the API
        self.busy = threading.Lock()

    def record(self, items: list[MovedArticle], destination: str, view: object) -> None:
        """Remember a finished move, leaving out articles that didn't change place.

        Args:
            items: The articles that were moved.
            destination: Category name they were moved to.
            view: Identifies the list they were moved from.
        """
        changed = [
            item
            for item in items
            if item.previous and item.previous != LOCATIONS[destination]
        ]
        if changed:
            self.moves.append(Move(items=changed, view=view))


def get_move_history(app: Any) -> MoveHistory:
    """Return the app's move history, creating it on first use."""
    history = getattr(app, "move_history", None)
    if not isinstance(history, MoveHistory):
        history = MoveHistory()
        app.move_history = history
    return history


def previous_location(article: dict[str, Any], category: str) -> str:
    """Return the API location of a listed article, or "" if unknown.

    Args:
        article: Article dict from a list.
        category: Category of that list, used if the article has no location.
    """
    location = article.get("location") or category
    return LOCATIONS.get(location, location if location != "custom" else "")


def location_label(location: str) -> str:
    """Return the name shown to the user for an API location."""
    names = {value: key for key, value in LOCATIONS.items()}
    return names.get(location, location).capitalize()


def move_batch(
    client: Any,
    history: MoveHistory,
    items: list[MovedArticle],
    destination: str,
    view: object,
) -> tuple[set[str], str | None]:
    """Move several articles and record the move. Blocks; run in a thread.

    Args:
        client: ReadwiseClient instance.
        history: Where to record the move.
        items: Articles to move.
        destination: Category name to move them to.
        view: Identifies the list they are moved from.

    Returns:
        IDs of the articles that were moved, and a message if some were not.
    """
    if not history.busy.acquire(blocking=False):
        return set(), _BUSY
    try:
        location = LOCATIONS[destination]
        moved, error = client.move_articles(
            {item.article_id: location for item in items}
        )
        history.record(
            [item for item in items if item.article_id in moved], destination, view
        )
    finally:
        history.busy.release()
    if error is None and len(moved) < len(items):
        error = "Readwise rejected the rest"
    return moved, error


def undo_last_move(client: Any, history: MoveHistory) -> tuple[Move | None, str | None]:
    """Move the articles of the latest move back. Blocks; run in a thread.

    Articles that could not be reached (network error, rate limit) stay in the
    history so that undo can be tried again. Articles that Readwise rejects,
    for example because they were deleted, are dropped from it.

    Args:
        client: ReadwiseClient instance.
        history: The moves made so far.

    Returns:
        The part of the move that was undone, or None if nothing was, and a
        message if something was not.
    """
    if not history.busy.acquire(blocking=False):
        return None, _BUSY
    try:
        if not history.moves:
            return None, "Nothing to undo"
        move = history.moves.pop()
        try:
            moved, error = client.move_articles(
                {item.article_id: item.previous for item in move.items}
            )
        except Exception:
            history.moves.append(move)
            raise
        restored = [item for item in move.items if item.article_id in moved]
        failed = [item for item in move.items if item.article_id not in moved]
        if failed and error:
            history.moves.append(Move(items=failed, view=move.view))
        elif failed:
            error = f"Readwise rejected {len(failed)} of {len(move.items)}"
        return (Move(items=restored, view=move.view) if restored else None), error
    finally:
        history.busy.release()


def restore_to_list(articles: list[dict[str, Any]], move: Move) -> int | None:
    """Put the articles of an undone move back into the list they came from.

    Args:
        articles: List to insert into; articles already in it are skipped.
        move: The undone move.

    Returns:
        Position of the first article put back, or None if all were present.
    """
    present = {str(article.get("id")) for article in articles}
    first: int | None = None
    # In order of position, so each index is right once it is inserted
    for item in sorted(move.items, key=lambda moved: moved.index):
        if item.article_id in present:
            continue
        index = min(item.index, len(articles))
        articles.insert(index, item.article)
        if first is None:
            first = index
    return first


def undo_message(move: Move) -> str:
    """Describe an undone move for a notification."""
    if len(move.items) == 1:
        item = move.items[0]
        title = str(item.article.get("title") or "Untitled")
        return f"“{title}” is back in {location_label(item.previous)}"
    return f"{len(move.items)} articles moved back"
