"""Prompt for picking the tag to filter an article list by."""

from typing import Any, ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList

# Returned for the option that removes the filter
ALL_ARTICLES = ""


class TagFilterScreen(ModalScreen[str | None]):
    """Pick a tag; dismisses with its name, ALL_ARTICLES, or None if cancelled."""

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("escape", "cancel", "Cancel"),
        Binding("down", "move(1)", "Down", show=False),
        Binding("up", "move(-1)", "Up", show=False),
    ]

    def __init__(
        self, tags: list[tuple[str, int]], filtered: bool, **kwargs: Any
    ) -> None:
        """Initialize the prompt.

        Args:
            tags: Tag names with their number of articles, in display order.
            filtered: Whether a filter is active and can be removed.
            **kwargs: Additional keyword arguments
        """
        super().__init__(**kwargs)
        self._tags = tags
        self._filtered = filtered
        self._shown: list[str] = []

    def compose(self) -> ComposeResult:
        """Create the prompt."""
        with Vertical(id="tag-container"):
            yield Input(placeholder="Filter by tag", id="tag-input")
            yield OptionList(id="tag-list")

    def on_mount(self) -> None:
        """Show every tag."""
        self._show_matching("")

    def on_input_changed(self, event: Input.Changed) -> None:
        """Narrow the list to tags containing the typed text."""
        self._show_matching(event.value)

    def _show_matching(self, text: str) -> None:
        """List the tags containing ``text`` and highlight the first."""
        wanted = text.strip().casefold()
        options = self.query_one(OptionList)
        options.clear_options()
        self._shown = []
        if self._filtered and not wanted:
            self._shown.append(ALL_ARTICLES)
            options.add_option("All articles")
        for tag, count in self._tags:
            if wanted in tag.casefold():
                self._shown.append(tag)
                options.add_option(Text(f"{tag} ({count})"))
        options.highlighted = 0 if self._shown else None

    def on_input_submitted(self) -> None:
        """Pick the highlighted tag."""
        highlighted = self.query_one(OptionList).highlighted
        if highlighted is not None:
            self.dismiss(self._shown[highlighted])

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Pick a clicked tag."""
        self.dismiss(self._shown[event.option_index])

    def action_move(self, step: int) -> None:
        """Move the highlight while the text field keeps the focus."""
        options = self.query_one(OptionList)
        if step > 0:
            options.action_cursor_down()
        else:
            options.action_cursor_up()

    def action_cancel(self) -> None:
        """Close the prompt without changing the filter."""
        self.dismiss(None)
