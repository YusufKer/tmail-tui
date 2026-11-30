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

### Passwords

tmail-tui uses t-mail (≥ 0.3.0) to find your password, in the same order as the `tmail` command:
environment variable → OS keyring (macOS Keychain / Windows DPAPI / Linux Secret Service) →
encrypted vault → `password_cmd`.

- **Keyring:** works with no prompt once `tmail account set-password` has stored it.
- **Encrypted vault:** you're asked for the vault passphrase in the app (or set `TMAIL_VAULT_PASS`).
  The passphrase is used once to decrypt your password and then discarded.
- **Nothing stored:** you're asked for the password. It's kept in memory for the session only.

tmail-tui never writes passwords to disk. Attachments staged for forwarding go to a private
(`0700`) temp folder that's deleted when the composer closes. To move an older plaintext
`.env` password into the keyring, run `tmail account secure`.

## Keys

| Main screen | | Composer | |
|---|---|---|---|
| `Enter` | open message / folder / draft | `Ctrl+S` | send |
| `Tab` | next pane | `Ctrl+D` | save draft |
| `c` | compose | `Ctrl+O` | browse for a file to attach |
| `r` / `a` | reply / reply all | `Tab` / `→` | in Attach: complete the path |
| | | `Esc` | close (asks before discarding) |
| `f` | forward (includes attachments) | | |
| `/` | search folder (`Esc` clears) | | |
| `g` / `m` | refresh / load 50 more | | |
| `s` | save attachments to `~/Downloads` | | |
| `d` | delete the highlighted account (sidebar) | | |
| `,` | settings | | |
| `q` | quit | | |

Recipient fields accept t-mail contact aliases, comma-separated. Opening a message marks it read.
Replies set `In-Reply-To`/`References` so they thread properly.

## Settings

Press `,` to open Settings. Changes apply immediately and are saved to
`~/.config/tmail-tui/settings.json`.

- **Layout:** *Stacked* (message below the list) or *Side by side* (message next to the list,
  with a compact two-line list).
- **Icons:** *Unicode* (emoji, the default — works in any terminal), *Nerd Font* (sharper
  glyphs; needs a [Nerd Font](https://www.nerdfonts.com) set as your terminal font), or *Off*.

## Development

```sh
git clone https://github.com/YusufKer/tmail-tui.git && cd tmail-tui
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/tmail-tui
```

## License

MIT
