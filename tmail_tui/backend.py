"""Thin, blocking wrapper around the t-mail library.

Every method here does network or disk I/O and is meant to be called from a
worker thread (see ``asyncio.to_thread`` in the UI). Nothing in this module
touches Textual.
"""

from __future__ import annotations

import email
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from email import policy
from email.utils import getaddresses
from pathlib import Path
from typing import Dict, List, Optional

from tmail.config import AccountConfig, ConfigError, ConfigStore, resolve_password
from tmail.contacts import ContactStore
from tmail.drafts import Draft, DraftStore
from tmail.fetcher import EmailSummary, FetchedEmail, FetchError, fetch_emails, list_folders, read_email
from tmail.history import HistoryStore
from tmail.mailer import MailError, build_message, send_email
from tmail.secrets_store import SecretStoreError

# Folders that exist only as containers and cannot be selected.
_NOSELECT_FOLDERS = {"[Gmail]", "[Google Mail]"}
_REPLY_PREFIX = re.compile(r"^\s*(re|aw|sv)\s*:", re.IGNORECASE)
_FWD_PREFIX = re.compile(r"^\s*(fwd?|wg)\s*:", re.IGNORECASE)


class NeedPassword(Exception):
    """Raised when the user must type something before we can authenticate.

    ``kind`` is "password" (no stored credential: ask for the account password) or
    "vault" (credential is in t-mail's encrypted vault: ask for the vault passphrase).
    """

    def __init__(self, address: str, kind: str = "password", detail: str = "") -> None:
        super().__init__(address)
        self.address = address
        self.kind = kind
        self.detail = detail


@dataclass
class ThreadHeaders:
    message_id: str = ""
    references: str = ""
    reply_to: str = ""


@dataclass
class Outgoing:
    to: List[str]
    subject: str
    body: str
    cc: List[str] = field(default_factory=list)
    bcc: List[str] = field(default_factory=list)
    attachments: List[str] = field(default_factory=list)
    markdown: bool = False
    signature: bool = True
    in_reply_to: str = ""
    references: str = ""


def split_list(value: str) -> List[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def format_addresses(header: str, exclude: Optional[set] = None) -> List[str]:
    """Turn a raw address header into entries t-mail's recipient parser accepts."""
    exclude = {e.lower() for e in (exclude or set())}
    out: List[str] = []
    seen = set()
    for name, addr in getaddresses([header]):
        if not addr or addr.lower() in exclude or addr.lower() in seen:
            continue
        seen.add(addr.lower())
        # t-mail splits recipients on commas, so names containing them are dropped.
        clean_name = name.replace('"', "").strip()
        out.append(f"{clean_name} <{addr}>" if clean_name and "," not in clean_name else addr)
    return out


def reply_subject(subject: str) -> str:
    return subject if _REPLY_PREFIX.match(subject) else f"Re: {subject}"


def forward_subject(subject: str) -> str:
    return subject if _FWD_PREFIX.match(subject) else f"Fwd: {subject}"


def display_folder(name: str) -> str:
    for prefix in ("[Gmail]/", "[Google Mail]/"):
        if name.startswith(prefix):
            return name[len(prefix):]
    return "Inbox" if name.upper() == "INBOX" else name


class MailBackend:
    def __init__(self, account_name: Optional[str] = None) -> None:
        self.store = ConfigStore()
        self.contacts = ContactStore(self.store.config_dir)
        self.drafts = DraftStore(self.store.config_dir)
        self.history = HistoryStore(self.store.config_dir)
        self.account: AccountConfig = self.store.get_account(account_name)
        self._passwords: Dict[str, str] = {}
        self._prompted: set = set()

    # ── accounts & credentials ────────────────────────────────────────────
    def accounts(self) -> List[AccountConfig]:
        return self.store.list_accounts()

    def switch_account(self, name: str) -> None:
        self.account = self.store.get_account(name)

    def remove_account(self, name: str) -> bool:
        """Delete an account from t-mail's config along with its saved password
        (Keychain/DPAPI/Secret Service, vault and legacy .env). Mail on the server is untouched.

        Returns False if it was the last account. Otherwise switches to t-mail's
        new default when the current account was the one removed.
        """
        if not self.store.remove_account(name):
            raise ConfigError(f"Account '{name}' not found.")
        self._passwords.pop(name, None)
        self._prompted.discard(name)
        if name != self.account.name:
            return True
        if not self.store.list_accounts():
            return False
        self.account = self.store.get_account(None)
        return True

    def password(self, vault_passphrase: Optional[str] = None) -> str:
        """Resolve the account password via t-mail (env, OS keyring, vault, password_cmd, .env).

        Never prompts on the terminal; raises NeedPassword so the UI can ask instead.
        """
        name = self.account.name
        if name not in self._passwords:
            try:
                self._passwords[name] = resolve_password(
                    self.account, allow_prompt=False, vault_passphrase=vault_passphrase
                )
            except ConfigError as exc:
                raise self._classify(exc) from exc
        return self._passwords[name]

    def _classify(self, exc: ConfigError) -> Exception:
        msg = str(exc)
        if isinstance(exc.__cause__, SecretStoreError) and "passphrase" in msg.lower():
            # "Vault passphrase required" or "Invalid vault passphrase or tampered vault entry".
            detail = "" if "required" in msg else "Wrong passphrase — try again."
            return NeedPassword(self.account.email, kind="vault", detail=detail)
        if "No password available" in msg or "No password found in" in msg:
            store = "OS keyring" if "keyring" in msg else "encrypted vault" if "vault" in msg else ""
            detail = (
                f"Nothing saved in the {store}. Run `tmail account set-password {self.account.name}` to store it."
                if store
                else ""
            )
            return NeedPassword(self.account.email, kind="password", detail=detail)
        return exc

    def unlock_vault(self, passphrase: str) -> None:
        """Decrypt this account's password from t-mail's vault. The passphrase itself is not kept."""
        self.password(vault_passphrase=passphrase)

    def set_password(self, secret: str) -> None:
        self._passwords[self.account.name] = secret
        self._prompted.add(self.account.name)

    def forget_prompted_password(self) -> None:
        """Drop a typed-in password after an auth failure so the user is asked again."""
        if self.account.name in self._prompted:
            self._passwords.pop(self.account.name, None)
            self._prompted.discard(self.account.name)

    def signature(self) -> str:
        return self.store.get_signature(self.account.name)

    # ── reading ───────────────────────────────────────────────────────────
    def folders(self) -> List[str]:
        names = list_folders(self.account, password=self.password(), allow_prompt=False)
        names = [n for n in names if n not in _NOSELECT_FOLDERS]
        inbox = [n for n in names if n.upper() == "INBOX"] or ["INBOX"]
        return inbox + [n for n in names if n.upper() != "INBOX"]

    def messages(self, folder: str, count: int, query: str = "") -> List[EmailSummary]:
        return fetch_emails(
            self.account,
            count=count,
            folder=folder,
            search_query=query,
            password=self.password(),
            allow_prompt=False,
        )

    def read(self, folder: str, uid: str) -> FetchedEmail:
        return read_email(
            self.account, uid, folder=folder, mark_read=True, password=self.password(), allow_prompt=False
        )

    def prefetch(self, folder: str, uids: List[str]) -> Dict[str, FetchedEmail]:
        """Fetch and parse several full messages over one IMAP connection, without marking them read."""
        # Same parsing as t-mail's read_email, but batched into a single UID FETCH.
        from tmail.fetcher import (
            _clean_header,
            _extract_body_and_attachments,
            _format_date,
            _open_imap,
            _parse_uid_flags_size,
            _quote_mailbox,
            _safe_logout,
        )

        if not uids:
            return {}
        client = _open_imap(self.account, password=self.password(), allow_prompt=False)
        try:
            client.select(_quote_mailbox(folder), readonly=True)
            status, data = client.uid("fetch", ",".join(uids), "(UID FLAGS BODY.PEEK[])")
            if status != "OK":
                return {}
            found: Dict[str, FetchedEmail] = {}
            for item in data or []:
                if not (isinstance(item, tuple) and len(item) >= 2):
                    continue
                uid, seen, _ = _parse_uid_flags_size(item[0])
                if not uid:
                    continue
                msg = email.message_from_bytes(item[1], policy=policy.default)
                body_text, body_html, att_names, att_payloads = _extract_body_and_attachments(msg)
                found[uid] = FetchedEmail(
                    uid=uid,
                    sender=_clean_header(msg.get("From", "")),
                    to=_clean_header(msg.get("To", "")),
                    cc=_clean_header(msg.get("Cc", "")),
                    subject=_clean_header(msg.get("Subject", "")) or "(no subject)",
                    date=_format_date(_clean_header(msg.get("Date", ""))),
                    seen=seen,
                    body_text=body_text,
                    body_html=body_html,
                    attachments=att_names,
                    _attachment_payloads=att_payloads,
                )
            return found
        finally:
            _safe_logout(client)

    def mark_seen(self, folder: str, uid: str) -> None:
        """Set the \\Seen flag on a message that was prefetched with BODY.PEEK."""
        from tmail.fetcher import _open_imap, _quote_mailbox, _safe_logout

        client = _open_imap(self.account, password=self.password(), allow_prompt=False)
        try:
            client.select(_quote_mailbox(folder))
            client.uid("store", uid, "+FLAGS", "(\\Seen)")
        finally:
            _safe_logout(client)

    def thread_headers(self, folder: str, uid: str) -> ThreadHeaders:
        """Fetch Message-ID/References/Reply-To, which t-mail's reader doesn't expose."""
        # Uses t-mail internals; threading is best-effort, so any failure is non-fatal.
        from tmail.fetcher import _open_imap, _quote_mailbox, _safe_logout

        try:
            client = _open_imap(self.account, password=self.password(), allow_prompt=False)
        except Exception:
            return ThreadHeaders()
        try:
            client.select(_quote_mailbox(folder), readonly=True)
            status, data = client.uid(
                "fetch", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID REFERENCES REPLY-TO)])"
            )
            for item in data or []:
                if isinstance(item, tuple) and len(item) >= 2:
                    msg = email.message_from_bytes(item[1], policy=policy.default)
                    return ThreadHeaders(
                        message_id=str(msg.get("Message-ID", "") or "").strip(),
                        references=" ".join(str(msg.get("References", "") or "").split()),
                        reply_to=str(msg.get("Reply-To", "") or "").strip(),
                    )
        except Exception:
            pass
        finally:
            _safe_logout(client)
        return ThreadHeaders()

    def stage_attachments(self, message: FetchedEmail) -> Optional[Path]:
        """Write a message's attachments to a private (0700) temp dir so they can be forwarded.

        The caller must pass the returned directory to ``discard_staged`` once the composer closes.
        """
        if not message.attachments:
            return None
        target = Path(tempfile.mkdtemp(prefix="tmail-tui-fwd-"))
        message.save_attachments(target)
        return target

    @staticmethod
    def discard_staged(directory: Optional[Path]) -> None:
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)

    def save_attachments(self, message: FetchedEmail, dest: Path) -> List[Path]:
        return message.save_attachments(dest)

    # ── sending & drafts ──────────────────────────────────────────────────
    def send(self, out: Outgoing) -> List[str]:
        to = self.contacts.resolve_recipients(out.to)
        cc = self.contacts.resolve_recipients(out.cc)
        bcc = self.contacts.resolve_recipients(out.bcc)
        if not to:
            raise MailError("Add at least one recipient in To.")
        msg, _ = build_message(
            from_addr=self.account.formatted_from(),
            to=to,
            cc=cc,
            subject=out.subject,
            body=out.body,
            content_type="markdown" if out.markdown else "plain",
            signature=self.signature() if out.signature else "",
            attachments=out.attachments,
        )
        if out.in_reply_to:
            msg["In-Reply-To"] = out.in_reply_to
            msg["References"] = f"{out.references} {out.in_reply_to}".strip()

        history = dict(
            account=self.account.name,
            from_addr=self.account.email,
            to=to,
            cc=cc,
            bcc_count=len(bcc),
            subject=out.subject,
            attachments=list(out.attachments),
        )
        try:
            send_email(
                account=self.account,
                message=msg,
                envelope_recipients=[*to, *cc, *bcc],
                password=self.password(),
                allow_prompt=False,
            )
        except (MailError, ConfigError) as exc:
            self.history.append(**history, status="failed", error=str(exc))
            raise
        self.history.append(**history, status="sent")
        return to

    def list_drafts(self) -> List[Draft]:
        return [d for d in self.drafts.list_all() if d.account in ("", self.account.name)]

    def save_draft(self, out: Outgoing, draft_id: Optional[str] = None) -> Draft:
        return self.drafts.save(
            to=out.to,
            cc=out.cc,
            bcc=out.bcc,
            subject=out.subject,
            body=out.body,
            attachments=out.attachments,
            account=self.account.name,
            content_type="markdown" if out.markdown else "plain",
            use_signature=out.signature,
            draft_id=draft_id,
        )

    def delete_draft(self, draft_id: str) -> None:
        self.drafts.remove(draft_id)


__all__ = [
    "ConfigError",
    "EmailSummary",
    "FetchError",
    "FetchedEmail",
    "MailBackend",
    "MailError",
    "NeedPassword",
    "Outgoing",
    "ThreadHeaders",
    "display_folder",
    "forward_subject",
    "format_addresses",
    "reply_subject",
    "split_list",
]
