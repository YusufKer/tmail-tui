"""Small modal dialogs: password prompt and discard confirmation."""

from __future__ import annotations

from typing import Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label


class PasswordScreen(ModalScreen[Optional[str]]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, address: str, kind: str = "password", detail: str = "") -> None:
        super().__init__()
        self.address = address
        self.kind = kind
        self.detail = detail

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            if self.kind == "vault":
                yield Label(f"t-mail vault passphrase to unlock [b]{self.address}[/b]")
                hint = "Used once to decrypt your password, then discarded."
            else:
                yield Label(f"Password / App Password for [b]{self.address}[/b]")
                hint = "Not stored — kept in memory for this session only."
            if self.detail:
                yield Label(self.detail, classes="error")
            yield Label(hint, classes="hint")
            yield Input(password=True, id="password")
            with Horizontal(classes="buttons"):
                yield Button("Unlock", variant="primary", id="ok")
                yield Button("Cancel", id="cancel")

    def on_input_submitted(self) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ok":
            self._submit()
        else:
            self.dismiss(None)

    def _submit(self) -> None:
        value = self.query_one("#password", Input).value
        if value:
            self.dismiss(value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):
    """A yes/no question. Cancel has focus so Enter alone never confirms."""

    BINDINGS = [Binding("escape,n", "choose(False)", "Cancel"), Binding("y", "choose(True)", "Confirm")]

    def __init__(self, title: str, message: str, confirm_label: str) -> None:
        super().__init__()
        self.title_text = title
        self.message = message
        self.confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.title_text, classes="title")
            yield Label(self.message, classes="hint")
            with Horizontal(classes="buttons"):
                yield Button(f"{self.confirm_label} (y)", variant="error", id="yes")
                yield Button("Cancel (n)", id="no")

    def on_mount(self) -> None:
        self.query_one("#no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_choose(self, confirmed: bool) -> None:
        self.dismiss(confirmed)


class DiscardScreen(ModalScreen[str]):
    """Returns "discard", "draft" or "keep"."""

    BINDINGS = [
        Binding("escape,n", "choose('keep')", "Keep editing"),
        Binding("y", "choose('discard')", "Discard"),
        Binding("d", "choose('draft')", "Save draft"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Discard this message?")
            with Horizontal(classes="buttons"):
                yield Button("Save draft (d)", variant="primary", id="draft")
                yield Button("Discard (y)", variant="error", id="discard")
                yield Button("Keep editing (n)", id="keep")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id)

    def action_choose(self, choice: str) -> None:
        self.dismiss(choice)
