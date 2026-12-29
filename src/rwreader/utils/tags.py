"""Adding and removing tags on articles."""

import asyncio
import logging
from collections import Counter
from typing import Any

from textual.screen import Screen

logger: logging.Logger = logging.getLogger(name=__name__)


def known_tags(client: Any, articles: list[dict[str, Any]]) -> list[str]:
    """Return tags to choose from: the library's, most used first, then others.

    Args:
        client: ReadwiseClient instance.
        articles: Articles whose tags are included even if not in the index.
    """
    index = getattr(client, "index", None)
    tags = [tag for tag, _ in index.tag_counts()] if index is not None else []
    used = Counter(tag for a in articles for tag in a.get("tags") or [])
    return list(dict.fromkeys([*tags, *(tag for tag, _ in used.most_common())]))


async def edit_tags(
    screen: Screen[Any], targets: list[dict[str, Any]], listed: list[dict[str, Any]]
) -> set[str]:
    """Ask which tags to add or remove and save the change.

    Must be called from a worker. Saving finishes, updates the articles and
    notifies even if the worker is cancelled because its screen was closed.

    Args:
        screen: The screen that asks.
        targets: Articles to change; their ``tags`` are updated once saved.
        listed: Articles whose tags are also offered.

    Returns:
        IDs of the articles that now have the wanted tags.
    """
    from ..ui.screens.tag_edit import TagEditScreen  # noqa: PLC0415

    app = screen.app
    client = getattr(app, "client", None)
    if client is None:
        app.notify("API client not available", severity="error")
        return set()
    loop = asyncio.get_running_loop()
    offered = await loop.run_in_executor(
        None, lambda: known_tags(client, [*targets, *listed])
    )
    changes: dict[str, bool] | None = await app.push_screen_wait(
        TagEditScreen(tags=offered, articles=targets)
    )
    if not changes:
        return set()
    if len(targets) > 1:
        app.notify(f"Tagging {len(targets)} articles...", title="Tags")

    def save() -> set[str]:
        try:
            updated, error = client.edit_tags(
                [str(article.get("id")) for article in targets],
                add=[tag for tag, wanted in changes.items() if wanted],
                remove=[tag for tag, wanted in changes.items() if not wanted],
            )
        except Exception as e:  # noqa: BLE001 - keep the TUI running
            logger.error(f"Error editing tags: {e}")
            updated, error = {}, str(e)
        for article in targets:
            tags = updated.get(str(article.get("id")))
            if tags is not None:
                article["tags"] = tags
        if error is None and len(updated) < len(targets):
            error = "Readwise rejected the rest"
        if error is None:
            message = "Tags saved"
            if len(targets) > 1:
                message = f"Tags saved on {len(targets)} articles"
        elif len(targets) > 1:
            message = f"Tagged {len(updated)} of {len(targets)}: {error}"
        else:
            message = f"Tags not saved: {error}"
        app.call_from_thread(
            app.notify,
            message,
            title="Tags",
            severity="information" if error is None else "error",
        )
        return set(updated)

    return await loop.run_in_executor(None, save)
