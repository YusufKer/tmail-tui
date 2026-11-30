"""TUI preferences, stored separately from t-mail's own config."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label, RadioButton, RadioSet

from tmail_tui.icons import ICON_STYLES

READER_VIEWS = {
    "formatted": "Formatted — HTML emails shown with headings, links and lists",
    "plain": "Plain text — the email's plain-text version",
}

LAYOUTS = {
    "stacked": "Stacked — message below the list",
    "side-by-side": "Side by side — message next to the list",
}


def settings_path() -> Path:
    override = os.environ.get("TMAIL_TUI_CONFIG_DIR")
    if override:
        base = Path(override).expanduser()
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config").expanduser() / "tmail-tui"
    return base / "settings.json"


@dataclass
class Settings:
    layout: str = "stacked"
    icons: str = "unicode"
    reader: str = "formatted"

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(settings_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        settings = cls(**{k: v for k, v in data.items() if k in known} if isinstance(data, dict) else {})
        if settings.layout not in LAYOUTS:
            settings.layout = cls.layout
        if settings.icons not in ICON_STYLES:
            settings.icons = cls.icons
        if settings.reader not in READER_VIEWS:
            settings.reader = cls.reader
        return settings

    def save(self) -> None:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)


class SettingsScreen(ModalScreen[None]):
    """Changes apply immediately and are saved as they're made."""

    BINDINGS = [Binding("escape", "close", "Close")]

    def compose(self) -> ComposeResult:
        settings = self.app.settings
        with Vertical(classes="dialog"):
            yield Label("Settings", classes="title")
            yield Label("Layout", classes="section")
            with RadioSet(id="layout"):
                for key, label in LAYOUTS.items():
                    yield RadioButton(label, value=key == settings.layout, name=key)
            yield Label("Message view (v switches per message)", classes="section")
            with RadioSet(id="reader"):
                for key, label in READER_VIEWS.items():
                    yield RadioButton(label, value=key == settings.reader, name=key)
            yield Label("Icons", classes="section")
            with RadioSet(id="icons"):
                for key, label in ICON_STYLES.items():
                    yield RadioButton(label, value=key == settings.icons, name=key)
            with Horizontal(classes="buttons"):
                yield Button("Done", variant="primary", id="done")

    def on_mount(self) -> None:
        # RadioSet's keyboard cursor starts on the first button; start it on the current choice.
        for radio_set in self.query(RadioSet):
            if radio_set.pressed_index >= 0:
                radio_set._selected = radio_set.pressed_index
        self.query_one("#layout", RadioSet).focus()

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        self.app.update_settings(**{event.radio_set.id: event.pressed.name})

    def on_button_pressed(self) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)
