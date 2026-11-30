"""Attachment path entry: inline path completion and a file picker dialog."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.suggester import Suggester
from textual.widgets import DirectoryTree, Input, Label


def last_segment(value: str) -> tuple[str, str]:
    """Split a comma-separated field into (everything before the last path, the last path)."""
    head, sep, tail = value.rpartition(",")
    lead = len(tail) - len(tail.lstrip())
    return head + sep + tail[:lead], tail[lead:]


def display_path(path: Path) -> str:
    """Show paths under the home directory with ~ to keep the field short."""
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


class PathSuggester(Suggester):
    """Suggests the first file or folder matching the path being typed after the last comma."""

    def __init__(self) -> None:
        # Paths are case-sensitive text, and the filesystem changes, so no casefolding or caching.
        super().__init__(use_cache=False, case_sensitive=True)

    async def get_suggestion(self, value: str) -> Optional[str]:
        prefix, partial = last_segment(value)
        if not partial:
            return None
        dir_text, _, base = partial.rpartition("/")
        dir_text = dir_text + "/" if partial.count("/") else ""
        if partial.startswith("~") and "/" not in partial:
            return None  # "~user" forms aren't worth completing
        lookup = Path(os.path.expanduser(dir_text or "."))
        try:
            entries = sorted(os.scandir(lookup), key=lambda e: e.name.lower())
        except OSError:
            return None
        for entry in entries:
            if not entry.name.startswith(base):
                continue
            if entry.name.startswith(".") and not base.startswith("."):
                continue
            slash = "/" if entry.is_dir() else ""
            if entry.name == base and not slash:
                continue  # already complete
            return f"{prefix}{dir_text}{entry.name}{slash}"
        return None


class AttachInput(Input):
    """Input whose Tab accepts the path suggestion when one is showing, else moves focus."""

    BINDINGS = [Binding("tab", "accept_or_next", "Complete path", show=False)]

    def __init__(self, value: str = "", **kwargs) -> None:
        super().__init__(value, suggester=PathSuggester(), **kwargs)

    def action_accept_or_next(self) -> None:
        if self.cursor_at_end and len(self._suggestion) > len(self.value):
            self.value = self._suggestion
            self.cursor_position = len(self.value)
        else:
            self.screen.focus_next()

    def add_path(self, path: Path) -> None:
        text = self.value.rstrip().rstrip(",").rstrip()
        prefix, partial = last_segment(text)
        # Replace a half-typed path; otherwise append after a comma.
        if partial and not Path(os.path.expanduser(partial)).is_file():
            text = prefix.rstrip().rstrip(",").rstrip()
        self.value = f"{text}, {display_path(path)}" if text else display_path(path)
        self.cursor_position = len(self.value)


class _Tree(DirectoryTree):
    show_hidden = False

    def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
        return [p for p in paths if self.show_hidden or not p.name.startswith(".")]


class FilePickerScreen(ModalScreen[Optional[Path]]):
    """Browse for a file. Dismisses with the chosen path, or None."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("backspace", "parent", "Parent folder"),
        Binding("full_stop", "toggle_hidden", "Hidden files"),
    ]

    def __init__(self, start: Optional[Path] = None) -> None:
        super().__init__()
        start = (start or Path.home()).expanduser()
        self.start = start if start.is_dir() else Path.home()

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog picker"):
            yield Label("Attach a file", classes="title")
            yield Label(display_path(self.start), id="picker-root", classes="hint")
            yield _Tree(self.start, id="picker-tree")
            yield Label("Enter: attach / open folder   ⌫: parent folder   .: hidden files   Esc: cancel", classes="hint")

    def on_mount(self) -> None:
        self.query_one(_Tree).focus()

    def on_directory_tree_file_selected(self, event: DirectoryTree.FileSelected) -> None:
        event.stop()
        self.dismiss(Path(event.path))

    def _set_root(self, path: Path) -> None:
        tree = self.query_one(_Tree)
        tree.path = path
        self.query_one("#picker-root", Label).update(display_path(path))

    def action_parent(self) -> None:
        current = Path(self.query_one(_Tree).path)
        if current.parent != current:
            self._set_root(current.parent)

    def action_toggle_hidden(self) -> None:
        tree = self.query_one(_Tree)
        tree.show_hidden = not tree.show_hidden
        tree.reload()

    def action_cancel(self) -> None:
        self.dismiss(None)
