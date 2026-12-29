"""Prompt for adding and removing tags on one or more articles."""

from typing import Any, ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static


class TagEditScreen(ModalScreen[dict[str, bool] | None]):
    """Mark tags to add or remove.

    Dismisses with the changed tags, True to add and False to remove, or None
    if cancelled.
    """

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "save", "Save", priority=True),
        Binding("down", "move(1)", "Down", show=False),
        Binding("up", "move(-1)", "Up", show=False),
    ]

    def __init__(
        self, tags: list[str], articles: list[dict[str, Any]], **kwargs: Any
    ) -> None:
        """Initialize the prompt.

        Args:
            tags: Tags to choose from, in display order.
            articles: The articles to tag.
            **kwargs: Additional keyword arguments
        """
        super().__init__(**kwargs)
        self._article_count = len(articles)
        # Number of the articles that have each tag
        self._counts = {
            tag: sum(tag in (article.get("tags") or []) for article in articles)
            for tag in tags
        }
        # Tags in use on the articles first, so they are easy to remove
        self._tags = sorted(tags, key=lambda tag: self._counts[tag] == 0)
        self._changes: dict[str, bool] = {}
        self._shown: list[str] = []

    def compose(self) -> ComposeResult:
        """Create the prompt."""
        title = "Tags"
        if self._article_count > 1:
            title += f" for {self._article_count} articles"
        with Vertical(id="tag-container"):
            yield Static(title, id="tag-title")
            yield Input(placeholder="Find or create a tag", id="tag-input")
            yield OptionList(id="tag-list")
            yield Static("Enter: add/remove  Ctrl+S: save  Esc: cancel", id="tag-hint")

    def on_mount(self) -> None:
        """Show every tag."""
        self._show_matching()

    def on_input_changed(self) -> None:
        """Narrow the list to tags containing the typed text."""
        self._show_matching()

    def _show_matching(self, highlight: int = 0) -> None:
        """List the tags containing the typed text, or offer to create one."""
        text = self.query_one(Input).value.strip()
        wanted = text.casefold()
        options = self.query_one(OptionList)
        options.clear_options()
        self._shown = [tag for tag in self._tags if wanted in tag.casefold()]
        # An exact match first, so that Enter picks it over longer tags
        self._shown.sort(key=lambda tag: tag.casefold() != wanted)
        options.add_options([Text(f"{self._mark(t)} {t}") for t in self._shown])
        if text and not any(tag.casefold() == wanted for tag in self._shown):
            self._shown.append(text)
            options.add_option(Text(f"+ Create “{text}”"))
        options.highlighted = (
            min(highlight, len(self._shown) - 1) if self._shown else None
        )

    def _mark(self, tag: str) -> str:
        """Show whether the articles will have the tag: all, some or none."""
        count = self._counts[tag]
        if tag in self._changes:
            return "✓" if self._changes[tag] else " "
        if count == 0:
            return " "
        return "✓" if count == self._article_count else "~"

    def _toggle(self, position: int) -> None:
        """Add or remove a tag; on a mixed selection: all, none, unchanged."""
        tag = self._shown[position]
        if tag not in self._counts:
            self._counts[tag] = 0
            self._tags.insert(0, tag)
        change = self._changes.pop(tag, None)
        if change is None:
            self._changes[tag] = self._counts[tag] < self._article_count
        elif change and self._counts[tag]:
            self._changes[tag] = False
        field = self.query_one(Input)
        if field.value:
            field.value = ""  # shows all tags again
        else:
            self._show_matching(highlight=position)

    def on_input_submitted(self) -> None:
        """Toggle the highlighted tag."""
        highlighted = self.query_one(OptionList).highlighted
        if highlighted is not None:
            self._toggle(highlighted)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Toggle a clicked tag."""
        self._toggle(event.option_index)
        self.query_one(Input).focus()

    def action_move(self, step: int) -> None:
        """Move the highlight while the text field keeps the focus."""
        options = self.query_one(OptionList)
        if step > 0:
            options.action_cursor_down()
        else:
            options.action_cursor_up()

    def action_save(self) -> None:
        """Close the prompt and save the changes."""
        self.dismiss(self._changes)

    def action_cancel(self) -> None:
        """Close the prompt without changing anything."""
        self.dismiss(None)
