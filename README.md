# tmail-tui

A terminal UI for [t-mail](https://github.com/DustinS2S/t-mail), built with [Textual](https://textual.textualize.io).
It uses t-mail as a library, so it reads the same accounts, passwords, contacts, signatures and drafts
from `~/.config/tmail`.

```
┌ Mail ─────────┐┌ Inbox ─────────────────────────────────────────┐
│ ACCOUNTS      ││   From        Subject                   Date   │
│ ● gmail       ││ ● Alice       Quarterly report          …      │
│   work        │└────────────────────────────────────────────────┘
│ FOLDERS       │┌ Message ───────────────────────────────────────┐
│   Inbox       ││ Quarterly report                               │
│   Sent Mail   ││ From  Alice <alice@example.com>                │
│ LOCAL         ││ …                                              │
│   Drafts      │└────────────────────────────────────────────────┘
```

## Install

Requires Python 3.9+ and `git`.

```sh
pipx install git+https://github.com/YusufKer/tmail-tui.git
# or: pip install git+https://github.com/YusufKer/tmail-tui.git
```

This also installs t-mail itself, so the `tmail` command becomes available too.

## Run

```sh
tmail init              # one-time: set up an account with t-mail
tmail-tui               # default t-mail account
tmail-tui -A work       # a specific account
```

If no password is stored, you'll be prompted for one
and it's kept in memory for the session only.

## Keys

| Main screen | | Composer | |
|---|---|---|---|
| `Enter` | open message / folder / draft | `Ctrl+S` | send |
| `Tab` | next pane | `Ctrl+D` | save draft |
| `c` | compose | `Esc` | close (asks before discarding) |
| `r` / `a` | reply / reply all | | |
| `f` | forward (includes attachments) | | |
| `/` | search folder (`Esc` clears) | | |
| `g` / `m` | refresh / load 50 more | | |
| `s` | save attachments to `~/Downloads` | | |
| `q` | quit | | |

Recipient fields accept t-mail contact aliases, comma-separated. Opening a message marks it read.
Replies set `In-Reply-To`/`References` so they thread properly.

## Development

```sh
git clone https://github.com/YusufKer/tmail-tui.git && cd tmail-tui
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/tmail-tui
```

## License

MIT
