"""Turn untrusted email content into something safe and readable in the terminal."""

from __future__ import annotations

import html
import os
import re
import tempfile
from pathlib import Path
from typing import List, Tuple

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter
from rich.style import Style
from rich.text import Text

# C0/C1 control characters (ESC included, so no terminal escape sequences survive) except tab
# and newline, plus Unicode bidi overrides that can make text display differently than it reads.
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f‪-‮⁦-⁩]")
_URL = re.compile(r"""(?:https?://|mailto:)[^\s<>"'()\[\]]+[^\s<>"'()\[\].,;:!?]""", re.IGNORECASE)
_SAFE_SCHEMES = ("http://", "https://", "mailto:")


# Whole escape sequences (CSI like ESC[31m, OSC like ESC]0;title BEL, and two-byte ESC codes), removed
# before stripping lone control characters so no leftover "[31m" fragments are shown.
_ESCAPE_SEQ = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-Z\\-_]")


def sanitize(text: str) -> str:
    """Strip anything that could drive the terminal or spoof text direction."""
    text = _ESCAPE_SEQ.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    return _UNSAFE.sub("", text)


def is_safe_link(href: str) -> bool:
    return href.strip().lower().startswith(_SAFE_SCHEMES)


# ── HTML → Markdown ──────────────────────────────────────────────────────────


class _EmailConverter(MarkdownConverter):
    def convert_img(self, el, text, parent_tags):
        # Terminals can't show images (and fetching them would reveal you opened the email).
        alt = (el.get("alt") or "").strip()
        return f"[image: {alt}]" if alt else ""

    def convert_a(self, el, text, parent_tags):
        href = (el.get("href") or "").strip()
        if not is_safe_link(href):
            return text  # drop javascript:, data:, file: and relative links, keep the text
        return super().convert_a(el, text, parent_tags)


def _is_hidden(tag) -> bool:
    style = (tag.get("style") or "").replace(" ", "").lower()
    return "display:none" in style or "mso-hide:all" in style or tag.has_attr("hidden")


def _unwrap_layout_tables(soup: BeautifulSoup) -> None:
    """Newsletters use tables for layout; only keep real data tables as Markdown tables."""
    for table in soup.find_all("table"):
        if table.find("th") and not table.find("table"):
            continue
        for part in table.find_all(["thead", "tbody", "tfoot", "tr", "td", "th"]):
            if part.find_parent("table") is table:
                part.name = "div"
        table.name = "div"


def html_to_markdown(source: str) -> str:
    soup = BeautifulSoup(source, "html.parser")
    for tag in soup(["script", "style", "head", "title", "meta", "link", "noscript", "iframe", "object", "svg"]):
        tag.decompose()
    for tag in soup.find_all(_is_hidden):  # e.g. newsletter "preheader" text
        tag.decompose()
    _unwrap_layout_tables(soup)
    markdown = _EmailConverter(heading_style="ATX", bullets="-", escape_misc=False).convert_soup(soup)
    markdown = sanitize(markdown).replace(" ", " ")
    lines = [line.rstrip() for line in markdown.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ── plain text ───────────────────────────────────────────────────────────────


def plain_to_text(body: str, link_action: str) -> Tuple[Text, List[str]]:
    """Style a plain-text body: dim quoted lines and the signature, make URLs clickable.

    ``link_action`` is a Textual action name taking a link index, e.g. "screen.open_link".
    Returns the Rich Text and the list of links (indexed by the click action).
    """
    out = Text()
    links: List[str] = []
    in_signature = False
    for line in sanitize(body).split("\n"):
        if line == "-- ":
            in_signature = True
        quoted = line.lstrip().startswith(">")
        base = "dim" if in_signature else "dim italic" if quoted else ""
        pos = 0
        for match in _URL.finditer(line):
            out.append(line[pos:match.start()], style=base)
            url = match.group(0)
            links.append(url)
            link_style = Style.parse(f"{base} underline cyan".strip()) + Style(
                meta={"@click": f"{link_action}({len(links) - 1})"}
            )
            out.append(url, style=link_style)
            pos = match.end()
        out.append(line[pos:] + "\n", style=base)
    out.rstrip()
    return out, links


# ── open in browser ──────────────────────────────────────────────────────────

# Blocks every remote fetch (tracking pixels, remote CSS/fonts, scripts) while keeping inline styles
# and embedded images, so opening an email in the browser doesn't tell the sender you read it.
_CSP = (
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
    "img-src data: cid:; style-src 'unsafe-inline'; font-src data:; form-action 'none'; base-uri 'none'\">"
)


def write_browser_copy(subject: str, body_html: str, body_text: str) -> Path:
    """Write a private (0700 dir, 0600 file) HTML copy of the message for a browser to open."""
    directory = Path(tempfile.mkdtemp(prefix="tmail-tui-view-"))
    target = directory / "message.html"
    if body_html.strip():
        soup = BeautifulSoup(body_html, "html.parser")
        # The CSP already blocks scripts and remote loads; also drop tags that could redirect the page.
        for tag in soup(["script", "meta", "base", "iframe", "object", "embed"]):
            tag.decompose()
        content = str(soup)
    else:
        content = f"<pre style='white-space:pre-wrap;font:14px monospace'>{html.escape(body_text)}</pre>"
    head = f"<meta charset='utf-8'>{_CSP}<title>{html.escape(subject)}</title>"
    page = f"<!doctype html><html><head>{head}</head><body>{content}</body></html>"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(page)
    return target
