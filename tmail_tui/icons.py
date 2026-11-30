"""Icon sets for the UI: plain Unicode/emoji, Nerd Font glyphs, or none."""

from __future__ import annotations

ICON_STYLES = {
    "unicode": "Unicode — emoji, works in any terminal",
    "nerd": "Nerd Font — needs a Nerd Font set in your terminal",
    "off": "Off",
}

# Unicode icons are emoji that render two cells wide by default (no variation selectors),
# so columns stay aligned. Nerd Font icons are Font Awesome glyphs from the Nerd Fonts set.
_SETS = {
    "unicode": {
        "inbox": "📥",
        "sent": "📤",
        "drafts": "📝",
        "trash": "🚮",
        "spam": "⛔",
        "archive": "📦",
        "all": "📬",
        "starred": "⭐",
        "important": "❗",
        "folder": "📁",
        "account": "👤",
        "attachment": "📎",
        "message": "📨",
    },
    "nerd": {
        "inbox": "",
        "sent": "",
        "drafts": "",
        "trash": "",
        "spam": "",
        "archive": "",
        "all": "",
        "starred": "",
        "important": "",
        "folder": "",
        "account": "",
        "attachment": "",
        "message": "",
    },
}

# Lower-cased display names (after "[Gmail]/" is stripped) for common providers.
_FOLDER_KINDS = {
    "inbox": "inbox",
    "sent": "sent",
    "sent mail": "sent",
    "sent items": "sent",
    "sent messages": "sent",
    "drafts": "drafts",
    "draft": "drafts",
    "trash": "trash",
    "bin": "trash",
    "deleted items": "trash",
    "deleted messages": "trash",
    "spam": "spam",
    "junk": "spam",
    "junk e-mail": "spam",
    "junk email": "spam",
    "bulk mail": "spam",
    "archive": "archive",
    "archives": "archive",
    "all mail": "all",
    "starred": "starred",
    "flagged": "starred",
    "important": "important",
}


def icon(style: str, name: str) -> str:
    return _SETS.get(style, {}).get(name, "")


def folder_icon(style: str, display_name: str) -> str:
    return icon(style, _FOLDER_KINDS.get(display_name.strip().lower(), "folder"))


def labelled(glyph: str, text: str) -> str:
    return f"{glyph} {text}" if glyph else text
