"""t-mail TUI: sidebar of accounts/folders, message list, reader and composer."""

from __future__ import annotations

import argparse
import asyncio
import atexit
import shutil
from datetime import date
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, List, Optional

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Input, Markdown, OptionList, Static
from textual.widgets.option_list import Option

from tmail_tui.backend import (
    ConfigError,
    EmailSummary,
    FetchedEmail,
    FetchError,
    MailBackend,
    NeedPassword,
    display_folder,
    format_addresses,
    forward_subject,
    reply_subject,
)
from tmail_tui.compose import ComposeRequest, ComposeScreen
from tmail_tui.icons import folder_icon, icon, labelled
from tmail_tui.render import html_to_markdown, is_safe_link, plain_to_text, sanitize, write_browser_copy
from tmail_tui.modals import ConfirmScreen, PasswordScreen
from tmail_tui.settings import Settings, SettingsScreen

PAGE_SIZE = 50
PREFETCH_BATCH = 10  # messages per IMAP round trip when prefetching bodies
PREFETCH_MAX_SIZE = 2_000_000  # leave big messages (usually attachments) to load on open
DRAFTS = "drafts"


@dataclass
class Row:
    """One line in the message list: an email summary or a local draft."""

    key: str
    who: str
    subject: str
    date: str
    unread: bool = False


class MessageTable(DataTable):
    """DataTable that re-fits its columns whenever its own size changes (e.g. on layout switch)."""

    def on_resize(self) -> None:
        if isinstance(self.screen, MailScreen):
            self.screen._fit_columns()


def _short_date(value: str) -> str:
    """Drop the year from this year's dates ("2026-11-30 10:00" -> "11-30 10:00")."""
    return value[5:] if value.startswith(f"{date.today().year}-") else value


def _short_sender(sender: str) -> str:
    name = sender.split("<", 1)[0].strip().strip('"')
    return name or sender.strip("<>")


class MailScreen(Screen):
    BINDINGS = [
        Binding("c", "compose", "Compose"),
        Binding("r", "reply", "Reply"),
        Binding("a", "reply_all", "Reply all"),
        Binding("f", "forward", "Forward"),
        Binding("slash", "search", "Search"),
        Binding("g", "refresh", "Refresh"),
        Binding("m", "more", "Load more"),
        Binding("s", "save_attachments", "Save attachments", show=False),
        Binding("d", "delete_account", "Delete account"),
        Binding("v", "toggle_view", "Formatted/plain", show=False),
        Binding("o", "open_in_browser", "Open in browser", show=False),
        Binding("tab", "cycle_focus", "Next pane", show=False),
        Binding("comma", "app.settings", "Settings"),
        Binding("q", "app.quit", "Quit"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.folder = "INBOX"
        self.query_text = ""
        self.count = PAGE_SIZE
        self.summaries: dict[str, EmailSummary] = {}
        self.rows: List[Row] = []
        self.links: List[str] = []  # clickable URLs in the plain-text view, by index
        self.view_mode = self.app.settings.reader  # "formatted" or "plain"
        # Keyed by (account, folder, uid): UIDs are only unique within one mailbox.
        self._markdown_cache: dict[tuple, str] = {}
        self._bodies: dict[tuple, FetchedEmail] = {}
        self.current: Optional[FetchedEmail] = None
        self.current_folder = ""
        self.folders: List[str] = ["INBOX"]

    @property
    def backend(self) -> MailBackend:
        return self.app.backend

    # ── layout ────────────────────────────────────────────────────────────
    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal():
            yield OptionList(id="sidebar")
            with Vertical(id="panes"):
                with Vertical(id="list-col"):
                    yield Input(placeholder="Search this folder… (Enter to search, Esc to clear)", id="search")
                    yield MessageTable(id="messages", cursor_type="row", zebra_stripes=False)
                with VerticalScroll(id="reader"):
                    yield Static(id="reader-header")
                    yield Static(Text("Select a message and press Enter to read it.", style="dim"), id="reader-body")
                    yield Markdown(id="reader-md", open_links=False)
        yield Static(id="status")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#messages", DataTable)
        self.apply_layout(self.app.settings.layout)
        self.query_one("#search").display = False
        self.query_one("#reader-md").display = False
        self.query_one("#sidebar").border_title = "Mail"
        self._set_list_title()
        self.query_one("#reader").border_title = labelled(self.icon("message"), "Message")
        self.render_sidebar([self.folder])
        self.boot()

    def on_resize(self) -> None:
        self.call_after_refresh(self._fit_columns)

    def icon(self, name: str) -> str:
        return icon(self.app.settings.icons, name)

    def folder_title(self, folder: str) -> str:
        if folder == DRAFTS:
            return labelled(self.icon("drafts"), "Drafts")
        name = display_folder(folder)
        return labelled(folder_icon(self.app.settings.icons, name), name)

    def apply_icons(self) -> None:
        """Re-render everything that shows icons after the icon style changes."""
        self.render_sidebar(self.folders)
        self._set_list_title()
        self.query_one("#reader").border_title = labelled(self.icon("message"), "Message")
        if self.current is not None:
            self._render_message(self.current)

    def _set_list_title(self) -> None:
        suffix = f" — “{self.query_text}”" if self.query_text else ""
        self.query_one("#messages").border_title = self.folder_title(self.folder) + suffix

    @property
    def side_by_side(self) -> bool:
        return self.has_class("side-by-side")

    def apply_layout(self, layout: str) -> None:
        """Switch between the list above the reader and the list beside it."""
        self.set_class(layout == "side-by-side", "side-by-side")
        table = self.query_one("#messages", DataTable)
        table.clear(columns=True)
        table.add_column("", key="flag", width=1)
        if self.side_by_side:
            # The list is narrow here, so each message gets two lines instead of three columns.
            table.add_column("Message", key="message")
            table.show_header = False
        else:
            table.add_column("From", key="from", width=24)
            table.add_column("Subject", key="subject")
            table.add_column("Date", key="date", width=16)
            table.show_header = True
        self._render_rows()
        self.call_after_refresh(self._fit_columns)

    def _fit_columns(self) -> None:
        """Give the stretchy column (Subject, or Message when side by side) whatever width is left."""
        table = self.query_one("#messages", DataTable)
        stretch_key = "message" if self.side_by_side else "subject"
        fixed = sum(c.width for k, c in table.columns.items() if k.value != stretch_key)
        padding = 2 * table.cell_padding * len(table.columns)
        stretch = next(c for k, c in table.columns.items() if k.value == stretch_key)
        stretch.auto_width = False
        stretch.width = max(10, table.scrollable_content_region.width - fixed - padding - 1)
        table.refresh()

    def _cells(self, row: Row) -> list:
        style = "bold" if row.unread else ""
        flag = Text("●", style="bold cyan") if row.unread else ""
        if self.side_by_side:
            text = Text(no_wrap=True, overflow="ellipsis")
            text.append(_short_date(row.date), style="dim")
            text.append("  ")
            text.append(row.who, style=style)
            text.append("\n")
            text.append(row.subject, style=style)
            return [flag, text]
        return [
            flag,
            Text(row.who, style=style, overflow="ellipsis", no_wrap=True),
            Text(row.subject, style=style, overflow="ellipsis", no_wrap=True),
            Text(row.date, style="dim"),
        ]

    def _render_rows(self) -> None:
        table = self.query_one("#messages", DataTable)
        cursor = table.cursor_row
        table.clear()
        height = 2 if self.side_by_side else 1
        for row in self.rows:
            table.add_row(*self._cells(row), key=row.key, height=height)
        self._fit_columns()
        if self.rows:
            table.move_cursor(row=min(max(cursor, 0), len(self.rows) - 1))

    def _refresh_row(self, row: Row) -> None:
        table = self.query_one("#messages", DataTable)
        for column_key, cell in zip(list(table.columns), self._cells(row)):
            table.update_cell(row.key, column_key, cell)

    # ── helpers ───────────────────────────────────────────────────────────
    def set_status(self, text: str) -> None:
        acct = self.backend.account
        self.query_one("#status", Static).update(f" {acct.email}  │  {text}")

    async def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run a blocking backend call off the UI thread, prompting for a password if needed."""
        while True:
            try:
                return await asyncio.to_thread(fn, *args, **kwargs)
            except NeedPassword as need:
                if not await self.app.ask_password(need):
                    raise FetchError("A password is required to continue.") from None
            except FetchError as exc:
                if "login failed" in str(exc):
                    self.backend.forget_prompted_password()
                raise

    def render_sidebar(self, folders: List[str]) -> None:
        sidebar = self.query_one("#sidebar", OptionList)
        sidebar.clear_options()
        self.folders = folders
        accounts = self.backend.accounts()
        if accounts:
            sidebar.add_option(Option(Text("ACCOUNTS", style="bold dim"), disabled=True))
            for acct in accounts:
                marker = "● " if acct.name == self.backend.account.name else "  "
                sidebar.add_option(Option(f"{marker}{labelled(self.icon('account'), acct.name)}", id=f"acct:{acct.name}"))
            sidebar.add_option(Option(Text(" ", style="dim"), disabled=True))
        sidebar.add_option(Option(Text("FOLDERS", style="bold dim"), disabled=True))
        for name in folders:
            sidebar.add_option(Option(f"  {self.folder_title(name)}", id=f"folder:{name}"))
        sidebar.add_option(Option(Text(" ", style="dim"), disabled=True))
        sidebar.add_option(Option(Text("LOCAL", style="bold dim"), disabled=True))
        sidebar.add_option(Option(f"  {self.folder_title(DRAFTS)}", id=DRAFTS))
        target = DRAFTS if self.folder == DRAFTS else f"folder:{self.folder}"
        try:
            sidebar.highlighted = sidebar.get_option_index(target)
        except Exception:
            pass

    # ── loading ───────────────────────────────────────────────────────────
    @work(exclusive=True, group="boot")
    async def boot(self) -> None:
        self.sub_title = self.backend.account.email
        self.set_status("Connecting…")
        try:
            await self.call(self.backend.password)
            folders = await self.call(self.backend.folders)
        except (FetchError, ConfigError) as exc:
            self.set_status("Not connected")
            self.notify(str(exc), title="Connection failed", severity="error", timeout=10)
            return
        self.render_sidebar(folders)
        self.load_messages()

    @work(exclusive=True, group="list")
    async def load_messages(self) -> None:
        table = self.query_one("#messages", DataTable)
        self._set_list_title()
        table.loading = True
        self.set_status(f"Loading {display_folder(self.folder)}…")
        try:
            if self.folder == DRAFTS:
                await self._load_drafts(table)
                return
            summaries = await self.call(self.backend.messages, self.folder, self.count, self.query_text)
        except (FetchError, ConfigError) as exc:
            self.set_status("Error")
            self.notify(str(exc), title="Could not load messages", severity="error", timeout=10)
            return
        finally:
            table.loading = False

        self.summaries = {s.uid: s for s in summaries}
        self.rows = [
            Row(s.uid, sanitize(_short_sender(s.sender)), sanitize(s.subject), s.date, unread=not s.seen)
            for s in summaries
        ]
        self._render_rows()
        unread = sum(1 for s in summaries if not s.seen)
        more = "  │  m: load more" if len(summaries) >= self.count else ""
        self.set_status(f"{display_folder(self.folder)}: {len(summaries)} shown, {unread} unread{more}")
        self.prefetch_bodies(self.folder, [s for s in summaries if s.size <= PREFETCH_MAX_SIZE])

    def _key(self, folder: str, uid: str) -> tuple:
        return (self.backend.account.name, folder, uid)

    @work(exclusive=True, group="prefetch")
    async def prefetch_bodies(self, folder: str, summaries: List[EmailSummary]) -> None:
        """Load message bodies in the background, top of the list first, so opening one is instant."""
        account = self.backend.account.name
        uids = [s.uid for s in summaries if (account, folder, s.uid) not in self._bodies]
        for start in range(0, len(uids), PREFETCH_BATCH):
            if self.backend.account.name != account:
                return
            try:
                fetched = await asyncio.to_thread(self.backend.prefetch, folder, uids[start : start + PREFETCH_BATCH])
            except Exception:
                return  # best-effort: messages still load on open
            for uid, message in fetched.items():
                key = (account, folder, uid)
                if key in self._bodies:
                    continue  # opened meanwhile; keep that copy
                if message.body_html.strip() and key not in self._markdown_cache:
                    self._markdown_cache[key] = await asyncio.to_thread(html_to_markdown, message.body_html)
                self._bodies[key] = message

    async def _load_drafts(self, table: DataTable) -> None:
        drafts = await asyncio.to_thread(self.backend.list_drafts)
        self.summaries = {}
        self.rows = [
            Row(
                d.id,
                sanitize("To: " + ", ".join(d.to)),
                sanitize(d.subject or "(no subject)"),
                d.created_at.replace("T", " ")[:16],
            )
            for d in drafts
        ]
        self._render_rows()
        self.set_status(f"Drafts: {len(drafts)}  │  Enter to edit")

    @work(exclusive=True, group="read")
    async def open_message(self, uid: str) -> None:
        reader = self.query_one("#reader", VerticalScroll)
        reader.loading = True
        folder = self.folder
        key = self._key(folder, uid)
        message: Optional[FetchedEmail] = self._bodies.get(key)
        try:
            if message is None:
                message = await self.call(self.backend.read, folder, uid)
                self._bodies[key] = message
            elif uid in self.summaries and not self.summaries[uid].seen:
                # Prefetched with BODY.PEEK, so set \Seen ourselves (in the background).
                message.seen = True
                self._mark_seen(folder, uid)
        except (FetchError, ConfigError) as exc:
            self.notify(str(exc), title="Could not open message", severity="error", timeout=10)
            return
        finally:
            reader.loading = False
        if message.body_html.strip() and key not in self._markdown_cache:
            # BeautifulSoup on a big newsletter can take a moment; keep the UI responsive.
            self._markdown_cache[key] = await asyncio.to_thread(html_to_markdown, message.body_html)
        self.current, self.current_folder = message, folder
        self._render_message(message)
        reader.scroll_home(animate=False)

        # Reflect the \Seen flag the server just set.
        summary = self.summaries.get(uid)
        if summary and not summary.seen:
            summary.seen = True
            row = next((r for r in self.rows if r.key == uid), None)
            if row is not None and uid in self.summaries:
                row.unread = False
                self._refresh_row(row)

    @work(group="mark-seen")
    async def _mark_seen(self, folder: str, uid: str) -> None:
        try:
            await asyncio.to_thread(self.backend.mark_seen, folder, uid)
        except Exception:
            pass  # the server just keeps it unread; the local view is already updated

    def _render_message(self, m: FetchedEmail) -> None:
        header = Text()
        header.append(sanitize(m.subject) + "\n", style="bold")
        rows = [("From", m.sender), ("To", m.to), ("Cc", m.cc), ("Date", m.date)]
        if m.attachments:
            names = ", ".join(labelled(self.icon("attachment"), sanitize(a)) for a in m.attachments)
            rows.append(("Attach", names + "   (s to save)"))
        for label, value in rows:
            if value:
                header.append(f"{label:<7}", style="bold cyan")
                header.append(sanitize(value) + "\n")
        header.rstrip()
        self.query_one("#reader-header", Static).update(header)

        body = self.query_one("#reader-body", Static)
        md = self.query_one("#reader-md", Markdown)
        markdown = self._markdown_cache.get(self._key(self.current_folder, m.uid), "")
        formatted = self.view_mode == "formatted" and bool(markdown)
        md.display, body.display = formatted, not formatted
        if formatted:
            md.update(markdown)
            self.links = []
        else:
            text, self.links = plain_to_text(m.body_text or "(no text content)", "screen.open_link")
            body.update(text)

        reader = self.query_one("#reader", VerticalScroll)
        reader.border_title = labelled(self.icon("message"), "Message")
        if markdown:
            view = "formatted" if formatted else "plain text"
            other = "plain text" if formatted else "formatted"
            reader.border_subtitle = f"{view} · v: {other} · o: browser"
        else:
            reader.border_subtitle = "plain text · o: browser"

    # ── links & views ─────────────────────────────────────────────────────
    def action_open_link(self, index: int) -> None:
        if 0 <= index < len(self.links):
            self._follow_link(self.links[index])

    @on(Markdown.LinkClicked, "#reader-md")
    def markdown_link(self, event: Markdown.LinkClicked) -> None:
        self._follow_link(event.href)

    def _follow_link(self, href: str) -> None:
        href = href.strip()
        if not is_safe_link(href):
            self.notify(f"Not opening non-web link: {href[:80]}", severity="warning")
            return
        if href.lower().startswith("mailto:"):
            address = href[7:].split("?", 1)[0]
            self._open_composer(ComposeRequest(to=[address] if address else []))
            return
        self.app.open_url(href)
        self.notify(href[:100], title="Opened in browser")

    def action_toggle_view(self) -> None:
        if self.current is None:
            return
        if not self._markdown_cache.get(self._key(self.current_folder, self.current.uid)):
            self.notify("This message only has a plain-text version.")
            return
        self.view_mode = "plain" if self.view_mode == "formatted" else "formatted"
        self._render_message(self.current)

    @work(group="browser")
    async def action_open_in_browser(self) -> None:
        m = self.current
        if m is None:
            self.notify("Open a message first.", severity="warning")
            return
        path = await asyncio.to_thread(write_browser_copy, sanitize(m.subject), m.body_html, m.body_text)
        # The browser needs a moment to read the file; remove it later, and on exit at the latest.
        atexit.register(shutil.rmtree, path.parent, True)
        self.set_timer(120, lambda: shutil.rmtree(path.parent, ignore_errors=True))
        self.app.open_url(path.as_uri())
        self.notify("Remote images and content are blocked.", title="Opened in browser")

    # ── events ────────────────────────────────────────────────────────────
    def _highlighted_account(self) -> Optional[str]:
        sidebar = self.query_one("#sidebar", OptionList)
        if not sidebar.has_focus or sidebar.highlighted is None:
            return None
        oid = sidebar.get_option_at_index(sidebar.highlighted).id or ""
        return oid.split(":", 1)[1] if oid.startswith("acct:") else None

    def check_action(self, action: str, parameters: tuple) -> Optional[bool]:
        # Only offer "Delete account" (and show it in the footer) while an account is highlighted.
        if action == "delete_account":
            return self._highlighted_account() is not None
        return True

    @on(OptionList.OptionHighlighted, "#sidebar")
    def sidebar_highlighted(self) -> None:
        self.refresh_bindings()

    def on_descendant_focus(self) -> None:
        self.refresh_bindings()

    def on_descendant_blur(self) -> None:
        self.refresh_bindings()

    @work(exclusive=True, group="accounts")
    async def action_delete_account(self) -> None:
        name = self._highlighted_account()
        if name is None:
            return
        acct = next((a for a in self.backend.accounts() if a.name == name), None)
        email = f" ({acct.email})" if acct else ""
        confirmed = await self.app.push_screen_wait(
            ConfirmScreen(
                "Delete account?",
                f"Removes “{name}”{email} from t-mail and deletes its saved password "
                "from your keychain/vault. Mail on the server is not affected. This can't be undone.",
                "Delete",
            )
        )
        if not confirmed:
            return
        current = self.backend.account.name
        try:
            remaining = await asyncio.to_thread(self.backend.remove_account, name)
        except (ConfigError, OSError) as exc:
            self.notify(str(exc), title="Could not delete account", severity="error", timeout=10)
            return
        if not remaining:
            self.app.exit(message="Deleted the last t-mail account. Run `tmail init` to add one.")
            return
        self.notify(f"Deleted account “{name}”.", title="Accounts")
        if name == current:
            self.folder, self.query_text, self.count = "INBOX", "", PAGE_SIZE
            self._clear_reader()
            self.query_one("#messages", DataTable).clear()
            self.render_sidebar(["INBOX"])
            self.boot()
        else:
            self.render_sidebar(self.folders)

    @on(OptionList.OptionSelected, "#sidebar")
    def sidebar_selected(self, event: OptionList.OptionSelected) -> None:
        oid = event.option.id or ""
        if oid.startswith("acct:"):
            name = oid.split(":", 1)[1]
            if name != self.backend.account.name:
                self.backend.switch_account(name)
                self.folder, self.query_text, self.count = "INBOX", "", PAGE_SIZE
                self._clear_reader()
                self.boot()
            return
        self.folder = DRAFTS if oid == DRAFTS else oid.split(":", 1)[1]
        self.query_text, self.count = "", PAGE_SIZE
        self.query_one("#messages", DataTable).focus()
        self.load_messages()

    @on(DataTable.RowSelected, "#messages")
    def row_selected(self, event: DataTable.RowSelected) -> None:
        key = str(event.row_key.value)
        if self.folder == DRAFTS:
            self._edit_draft(key)
        else:
            self.open_message(key)

    @on(Input.Submitted, "#search")
    def search_submitted(self, event: Input.Submitted) -> None:
        self.query_text = event.value.strip()
        self.count = PAGE_SIZE
        self.query_one("#messages", DataTable).focus()
        self.load_messages()

    def on_key(self, event) -> None:
        search = self.query_one("#search", Input)
        if event.key == "escape" and search.has_focus:
            event.stop()
            search.value = ""
            search.display = False
            self.query_one("#messages", DataTable).focus()
            if self.query_text:
                self.query_text = ""
                self.load_messages()

    def _clear_reader(self) -> None:
        self.current = None
        self.query_one("#reader-header", Static).update("")
        self.query_one("#reader-body", Static).update("")

    # ── actions ───────────────────────────────────────────────────────────
    def action_cycle_focus(self) -> None:
        order = ["#sidebar", "#messages", "#reader"]
        focused = self.focused
        ids = [self.query_one(sel) for sel in order]
        idx = next((i for i, w in enumerate(ids) if w is focused), -1)
        ids[(idx + 1) % len(ids)].focus()

    def action_search(self) -> None:
        if self.folder == DRAFTS:
            return
        search = self.query_one("#search", Input)
        search.display = True
        search.value = self.query_text
        search.focus()

    def action_refresh(self) -> None:
        self.load_messages()

    def action_more(self) -> None:
        if self.folder != DRAFTS:
            self.count += PAGE_SIZE
            self.load_messages()

    def action_compose(self) -> None:
        self._open_composer(ComposeRequest())

    def action_reply(self) -> None:
        self._reply(all_recipients=False)

    def action_reply_all(self) -> None:
        self._reply(all_recipients=True)

    @work(exclusive=True, group="reply")
    async def _reply(self, all_recipients: bool) -> None:
        m = self.current
        if m is None:
            self.notify("Open a message first.", severity="warning")
            return
        headers = await self.call(self.backend.thread_headers, self.current_folder, m.uid)
        me = {self.backend.account.email}
        to = format_addresses(headers.reply_to or m.sender)
        cc: List[str] = []
        if all_recipients:
            cc = format_addresses(f"{m.to}, {m.cc}", exclude=me | {a.split("<")[-1].strip(">") for a in to})
        self._open_composer(
            ComposeRequest(
                title="Reply all" if all_recipients else "Reply",
                to=to,
                cc=cc,
                subject=reply_subject(m.subject),
                body=f"\n\nOn {m.date}, {m.sender} wrote:\n" + _quote(m.body_text),
                in_reply_to=headers.message_id,
                references=headers.references,
                focus_body=True,
            )
        )

    @work(exclusive=True, group="reply")
    async def action_forward(self) -> None:
        m = self.current
        if m is None:
            self.notify("Open a message first.", severity="warning")
            return
        staged = await asyncio.to_thread(self.backend.stage_attachments, m)
        intro = (
            "\n\n---------- Forwarded message ----------\n"
            f"From: {m.sender}\nDate: {m.date}\nSubject: {m.subject}\nTo: {m.to}\n"
            + (f"Cc: {m.cc}\n" if m.cc else "")
            + "\n"
        )
        self._open_composer(
            ComposeRequest(
                title="Forward",
                subject=forward_subject(m.subject),
                body=intro + m.body_text,
                attachments=[str(p) for p in sorted(staged.iterdir())] if staged else [],
            ),
            staged=staged,
        )

    def _edit_draft(self, draft_id: str) -> None:
        draft = self.backend.drafts.get(draft_id)
        if draft is None:
            self.notify("Draft not found.", severity="error")
            return
        self._open_composer(
            ComposeRequest(
                title="Edit draft",
                to=draft.to,
                cc=draft.cc,
                bcc=draft.bcc,
                subject=draft.subject,
                body=draft.body,
                attachments=draft.attachments,
                markdown=draft.content_type == "markdown",
                signature=draft.use_signature,
                draft_id=draft.id,
            )
        )

    def _open_composer(self, request: ComposeRequest, staged: Optional[Path] = None) -> None:
        def after(_sent: Optional[bool]) -> None:
            # Forwarded attachments only live on disk while the composer is open.
            self.backend.discard_staged(staged)
            if self.folder == DRAFTS:
                self.load_messages()

        self.app.push_screen(ComposeScreen(request), after)

    @work(group="save")
    async def action_save_attachments(self) -> None:
        m = self.current
        if m is None or not m.attachments:
            self.notify("This message has no attachments.", severity="warning")
            return
        dest = Path.home() / "Downloads"
        saved = await asyncio.to_thread(self.backend.save_attachments, m, dest)
        self.notify("\n".join(str(p) for p in saved), title=f"Saved {len(saved)} attachment(s)")


def _quote(body: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in body.rstrip().splitlines()) + "\n"


class TMailTUI(App):
    CSS_PATH = "app.tcss"
    TITLE = "t-mail"

    def __init__(self, backend: MailBackend) -> None:
        super().__init__()
        self.backend = backend
        self.settings = Settings.load()
        self._password_lock = asyncio.Lock()

    def on_mount(self) -> None:
        self.push_screen(MailScreen())

    def action_settings(self) -> None:
        if not isinstance(self.screen, SettingsScreen):
            self.push_screen(SettingsScreen())

    def update_settings(self, **changes: Any) -> None:
        """Apply setting changes live and save them."""
        for name, value in changes.items():
            setattr(self.settings, name, value)
        try:
            self.settings.save()
        except OSError as exc:
            self.notify(f"Could not save settings: {exc}", severity="error")
        for screen in self.screen_stack:
            if isinstance(screen, MailScreen):
                if "layout" in changes:
                    screen.apply_layout(self.settings.layout)
                if "icons" in changes:
                    screen.apply_icons()
                if "reader" in changes:
                    screen.view_mode = self.settings.reader
                    if screen.current is not None:
                        screen._render_message(screen.current)

    async def ask_password(self, need: NeedPassword) -> bool:
        """Ask for the account password or vault passphrase; False if the user cancels.

        Concurrent callers share one prompt. Must run in a worker.
        """
        async with self._password_lock:
            try:
                await asyncio.to_thread(self.backend.password)
                return True  # another caller already supplied it
            except NeedPassword as current:
                need = current
            while True:
                secret = await self.push_screen_wait(PasswordScreen(need.address, need.kind, need.detail))
                if not secret:
                    return False
                if need.kind == "password":
                    self.backend.set_password(secret)
                    return True
                try:
                    await asyncio.to_thread(self.backend.unlock_vault, secret)
                    return True
                except NeedPassword as retry:
                    need = retry  # wrong passphrase: the next prompt says so


def main() -> None:
    parser = argparse.ArgumentParser(prog="tmail-tui", description="Terminal UI for t-mail.")
    parser.add_argument("-A", "--account", help="t-mail account name (defaults to t-mail's default)")
    args = parser.parse_args()
    try:
        backend = MailBackend(args.account)
    except ConfigError as exc:
        raise SystemExit(f"tmail-tui: {exc}\nRun `tmail init` to configure an account first.")
    TMailTUI(backend).run()


if __name__ == "__main__":
    main()
