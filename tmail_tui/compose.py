"""Full-screen editor for new messages, replies, forwards and drafts."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Checkbox, Footer, Input, Label, TextArea

from tmail_tui.attachments import AttachInput, FilePickerScreen, last_segment
from tmail_tui.icons import icon, labelled
from tmail_tui.backend import ConfigError, MailError, NeedPassword, Outgoing, split_list
from tmail_tui.modals import DiscardScreen


@dataclass
class ComposeRequest:
    title: str = "New message"
    to: List[str] = field(default_factory=list)
    cc: List[str] = field(default_factory=list)
    bcc: List[str] = field(default_factory=list)
    subject: str = ""
    body: str = ""
    attachments: List[str] = field(default_factory=list)
    markdown: bool = False
    signature: bool = True
    in_reply_to: str = ""
    references: str = ""
    draft_id: Optional[str] = None
    focus_body: bool = False


class ComposeScreen(Screen[bool]):
    """Dismisses with True when the message was sent."""

    BINDINGS = [
        Binding("ctrl+s", "send", "Send", priority=True),
        Binding("ctrl+d", "save_draft", "Save draft", priority=True),
        Binding("ctrl+o", "pick_file", "Attach file", priority=True),
        Binding("escape", "close", "Close"),
    ]

    def __init__(self, request: ComposeRequest) -> None:
        super().__init__()
        self.request = request
        self._initial: Optional[Outgoing] = None
        self._busy = False

    def compose(self) -> ComposeResult:
        req = self.request
        backend = self.app.backend
        with Vertical(id="compose"):
            yield Label(req.title, id="compose-title")
            with Grid(id="compose-fields"):
                yield Label("From")
                yield Label(backend.account.formatted_from(), id="from")
                yield Label("To")
                yield Input(", ".join(req.to), placeholder="alias or name <addr@host>, …", id="to")
                yield Label("Cc")
                yield Input(", ".join(req.cc), id="cc")
                yield Label("Bcc")
                yield Input(", ".join(req.bcc), id="bcc")
                yield Label("Subject")
                yield Input(req.subject, id="subject")
                yield Label("Attach")
                yield AttachInput(
                    ", ".join(req.attachments), placeholder="~/path/file.pdf, …  (Tab completes, Ctrl+O browses)", id="attach"
                )
            yield TextArea(req.body, id="body", soft_wrap=True, show_line_numbers=False)
            with Horizontal(id="compose-bar"):
                yield Checkbox("Markdown", req.markdown, id="markdown")
                yield Checkbox("Signature", req.signature, id="signature", disabled=not backend.signature())
                yield Button(labelled(icon(self.app.settings.icons, "attachment"), "Attach… ^O"), id="pick")
                yield Label("", id="compose-status")
                yield Button("Send", variant="primary", id="send")
                yield Button("Save draft", id="draft")
                yield Button("Discard", variant="error", id="discard")
        yield Footer()

    def on_mount(self) -> None:
        self._initial = self._outgoing()
        if self.request.focus_body:
            body = self.query_one("#body", TextArea)
            body.focus()
            body.move_cursor((0, 0))
        else:
            self.query_one("#to", Input).focus()

    def _outgoing(self) -> Outgoing:
        val = lambda wid: self.query_one(f"#{wid}", Input).value  # noqa: E731
        return Outgoing(
            to=split_list(val("to")),
            cc=split_list(val("cc")),
            bcc=split_list(val("bcc")),
            subject=val("subject").strip(),
            body=self.query_one("#body", TextArea).text,
            attachments=split_list(val("attach")),
            markdown=self.query_one("#markdown", Checkbox).value,
            signature=self.query_one("#signature", Checkbox).value,
            in_reply_to=self.request.in_reply_to,
            references=self.request.references,
        )

    def _set_status(self, text: str) -> None:
        self.query_one("#compose-status", Label).update(text)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        actions = {"pick": self.action_pick_file, "send": self.action_send, "draft": self.action_save_draft, "discard": self.action_close}
        actions[event.button.id]()

    def action_send(self) -> None:
        if not self._busy:
            self._send()

    @work(exclusive=True, group="send")
    async def _send(self) -> None:
        out = self._outgoing()
        if not out.subject and not out.body.strip():
            self.notify("Message is empty.", severity="warning")
            return
        self._busy = True
        self._set_status("Sending…")
        try:
            while True:
                try:
                    recipients = await asyncio.to_thread(self.app.backend.send, out)
                    break
                except NeedPassword as need:
                    if not await self.app.ask_password(need):
                        self._set_status("")
                        return
        except (MailError, ConfigError, ValueError) as exc:
            self.app.backend.forget_prompted_password()
            self._set_status("")
            self.notify(str(exc), title="Send failed", severity="error", timeout=10)
            return
        finally:
            self._busy = False
        if self.request.draft_id:
            await asyncio.to_thread(self.app.backend.delete_draft, self.request.draft_id)
        self.app.notify(f"Sent to {', '.join(recipients)}", title="Sent")
        self.dismiss(True)

    @work(group="pick")
    async def action_pick_file(self) -> None:
        field = self.query_one("#attach", AttachInput)
        _, partial = last_segment(field.value)
        start = Path(os.path.expanduser(partial)) if partial else None
        if start is not None and not start.is_dir():
            start = start.parent
        chosen = await self.app.push_screen_wait(FilePickerScreen(start))
        if chosen is not None:
            field.add_path(chosen)
        field.focus()

    def action_save_draft(self) -> None:
        try:
            draft = self.app.backend.save_draft(self._outgoing(), draft_id=self.request.draft_id)
        except OSError as exc:
            self.notify(f"Could not save draft: {exc}", severity="error")
            return
        self.app.notify(f"Draft {draft.id} saved", title="Drafts")
        self.dismiss(False)

    @work
    async def action_close(self) -> None:
        if self._busy:
            return
        if self._outgoing() == self._initial:
            self.dismiss(False)
            return
        choice = await self.app.push_screen_wait(DiscardScreen())
        if choice == "draft":
            self.action_save_draft()
        elif choice == "discard":
            self.dismiss(False)
