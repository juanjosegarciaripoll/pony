---
title: CLI Reference
---

# CLI Reference

All commands are invoked as `pony <command>` (or `uv run pony <command>`).

## Global flags

These flags can be used with any command.

| Flag | Description |
|---|---|
| `--config <path>` | Use a specific config file instead of the default location |
| `--debug` | Enable verbose debug logging to stderr |
| `--theme NAME` | Override the configured Textual theme for this session |
| `--list-themes` | Print every available Textual theme name and exit |
| `--version` | Print the Pony Express version and exit |

---

## `pony tui`

Launch the interactive terminal UI.

```
pony tui [account]
```

| Argument | Description |
|---|---|
| `account` | Optional: focus the given account on startup |

```
pony tui
pony tui Personal
```

See the [TUI](tui.md) page for full keyboard reference. Inside the TUI,
++f2++ switches to the calendar.

---

## `pony web`

Serve the browser interface, which offers what the terminal offers:
folders, the message list, the reader, triage, search, compose and send,
the contacts browser, and the calendar's agenda, day, week and month
views. It needs the `web` extra (`pip install 'pony[web]'`).

```
pony web [--host ADDRESS] [--port PORT] [--no-token]
```

| Flag | Description |
|---|---|
| `--host` | Address to bind (default `127.0.0.1`) |
| `--port` | Port to bind (default `8730`) |
| `--no-token` | Serve without the access token |

```
pony web                        # http://127.0.0.1:8730/?token=…
pony web --port 9000
pony web --host 100.101.102.103 # a tailnet address
```

The printed URL carries a one-time access token, which the browser then
keeps in a cookie for a year — so a phone needs the long link only the
first time. Bound to loopback, the only way in is from the machine
itself; published through a tailnet, either by binding the tailnet
address or by pointing `tailscale serve` at the loopback port, the
device is already authenticated and `--no-token` is reasonable.

It shares the terminal's keymap, so the same keys do the same things and
++f1++ lists them; every key that changes something has a button too.
It syncs — ++g++, or the Sync button — holding one sync slot of its own,
and runs the periodic sync when `background_sync_enabled` is set.

++shift+q++ stops the server and closes the tab, as it quits the
terminal. The server is asked to stop itself, because a page cannot end
a process; if the browser refuses to close a tab it did not open, the
page says that Pony has stopped instead of leaving a window that no
longer works.

There is deliberately no login form: one configuration file holds one
user's credentials, so serving several people means an instance each.

The [Browser Interface](web.md) page is the full reference: the pages,
the keyboard, the buttons a phone needs, syncing, and what stands
between the port and the mail.

---

## `pony calendar`

Run a calendar command. Everything after `calendar` belongs to the
calendar's own parser, so its subcommands, flags and help are reached
verbatim:

```
pony calendar --help
pony calendar sync
pony calendar list
pony calendar add --account personal --calendar work \
    --summary "Design review" --start 2026-03-05T14:00 \
    --attendee ana@example.com
pony calendar import invite.ics
pony calendar doctor --remote
```

The configuration comes from Pony's own file, where the calendar's settings
live under `[calendar]` (see
[Configuration](configuration.md#calendar)). Without that table the command
reports that no calendar is configured.

| Subcommand | What it does |
|---|---|
| `sync [--account NAME] [--force]` | Synchronise every configured account, or one. `--force` drops each calendar's stored CTag so the run re-fetches everything — the way out of a stale cache. |
| `list [--account N] [--calendar N] [--limit 50] [--since DT] [--until DT]` | One line per component: start, kind, UID, summary. Trashed entries are left out. |
| `show UID` | Full detail for one component. |
| `add --account N --calendar N --summary S --start DT [--end DT] [--uid U] [--attendee EMAIL]…` | Create an event locally; the next sync uploads it. |
| `edit UID [--summary S] [--start DT] [--end DT] [--attendee EMAIL]…` | Change an existing event. `--attendee` replaces the attendee list rather than adding to it. |
| `rm UID` | Mark a component trashed. The next sync deletes it on the server and purges it locally. |
| `import PATH… [--account N] [--calendar N] [--on-conflict skip\|replace\|rename] [--no-sync] [-y]` | Ingest `.ics` files or directories of them. See [Calendar → Importing an `.ics` file](calendar.md#importing-an-ics-file). |
| `doctor [--remote] [--debug]` | Check the local state. `--remote` adds redacted CalDAV probes — counts only, never tokens, hrefs or event bodies. |
| `reset [-y] [--force]` | Delete the local index and mirror so the next sync rebuilds them. Configuration and OAuth tokens are kept. |
| `tui [--theme NAME] [--list-themes]` | Open the calendar on its own, without the mail reader. |
| `mcp` | Run the calendar's MCP server over stdio, bridging to a running instance when it finds one. |

`--account`, `--calendar` and `--uid` take the names as `pony calendar list`
prints them. Date-times are ISO 8601 (`2026-03-05T14:00`), and **a value
with no timezone is read as UTC**, not as local time; write
`2026-03-05T14:00+01:00` to be explicit.

`pony calendar tui` opens the calendar on its own; ++f2++ inside `pony tui`
is the usual way in. `pony calendar some-event.ics` opens it with an import
dialog for that file.

`pony calendar init`, `account add|list|rm`, `config edit` and
`oauth authorize` edit the `[calendar]` table of the config file this run is
using, which is the same file and the same table `pony config edit` opens.
Everything outside the table is kept byte for byte, comments included; the
table itself is written from the configuration, so a comment *inside* it is
not preserved. `config edit` is the exception — it opens the whole file in
`$EDITOR` and keeps exactly what you typed, saving it only if it parses.

---

## `pony sync`

Synchronise all (or one) IMAP accounts with their remote servers. Pony shows a
summary of planned operations and asks for confirmation before making any
changes. Progress bars track scanning and execution.

```
pony sync [account] [--yes] [--dry-run]
```

| Argument | Description |
|---|---|
| `account` | Optional: only sync this account |
| `--yes` | Skip the confirmation prompt and execute immediately. Folders held back by a [safety halt](synchronization.md#safety-halts) are confirmed too |
| `--dry-run` | Print the plan and exit without executing it |

```
pony sync
pony sync Work --yes
pony sync --dry-run
```

`--dry-run` stops after the plan, so nothing is written: no index row, no
mirror file, no server mutation. Planning itself is not free and not offline
— it connects to the server, authenticates, issues `STATUS` per folder and,
on the medium or slow path, `FETCH`es flags and `Message-ID` headers, and it
reads the index to compare against. It is the way to see what a sync would do
before letting it, which is worth doing after a `pony reindex`.

### Example output

```
Sync plan for Personal
  INBOX        : 3 new, 0 deleted, 1 flag update
  Archive      : 0 new, 0 deleted, 0 flag updates
  Sent Mail    : 2 new (read-only)

Proceed? [y/N] y

Personal: 5 new message(s), 1 flag update(s) from server, 0 flag push(es) to server
```

Local accounts are skipped silently.

---

## `pony compose`

Open the composer directly, bypassing the TUI.

```
pony compose [--account name] [--to addr] [--cc addr] [--bcc addr]
             [--subject text] [--body text] [--markdown | --no-markdown]
```

| Flag | Description |
|---|---|
| `--account` | Account to compose from (default: first account in config) |
| `--to` | Pre-fill the To field |
| `--cc` | Pre-fill the Cc field |
| `--bcc` | Pre-fill the Bcc field |
| `--subject` | Pre-fill the Subject line |
| `--body` | Pre-fill the message body |
| `--markdown` | Enable Markdown mode (overrides account default) |
| `--no-markdown` | Disable Markdown mode (overrides account default) |

```
pony compose --to alice@example.com --subject "Hello"
pony compose --account Work --markdown
```

See the [Composer](composer.md) page for full usage.

---

## `pony search`

Search the local index and print matching messages.

```
pony search [query]
```

If `query` is omitted, Pony prompts for one interactively.

### Query syntax

| Token | Matches |
|---|---|
| `word` | Body text containing *word* |
| `from:alice` | From address containing *alice* |
| `to:bob` | To address containing *bob* |
| `cc:carol` | Cc address containing *carol* |
| `subject:hello` | Subject containing *hello* |
| `body:text` | Body containing *text* (explicit) |
| `"quoted phrase"` | Exact phrase (any field prefix applies) |

Multiple tokens for the same field are AND-joined, and so are tokens for
different fields — every term must match, though each may match a different
field. Matching always ignores case and diacritics.

```
pony search "from:alice subject:project"
pony search "quarterly report"
```

---

## `pony doctor`

Inspect the local setup and report any problems. Checks include Python version,
config parsing, index DB accessibility, per-account mirror path existence and
writability, mirror integrity (orphan files, stale index rows), and optional
dependency availability.

```
pony doctor
```

### Example output

The paths come first, because "which directory is this run using?" is the
question that brings most people here:

```
Pony Express doctor

Paths:
  Config file:  ~/.config/pony/config.toml
  Data dir:     ~/.local/share/pony
  Log dir:      ~/.local/share/pony/logs
  Index DB:     ~/.local/share/pony/index.sqlite3
  Calendar dir: ~/.local/share/pony/calendar

Checks:
  [OK   ] Python version: 3.13.5
  [OK   ] Config file: 1 account(s): personal
  [WARN ] Index database: Not yet created (run "pony sync" first): …
  [WARN ] Mirror "personal": Does not exist (created on first sync): …
  [OK   ] Calendar: Not configured (add a [calendar] table to enable it)
  [OK   ] Markdown renderer: markdown-it-py available

4 OK, 2 warnings
```

Exit code is 1 when any check reports ERROR, and 0 otherwise — a warning is
not a failure, because a fresh install legitimately has no index and no
mirror yet. A config that will not load is an ERROR and the report quotes
the loader's own reason for it, which is the sentence worth having when the
version or a required key is the problem.

---

## `pony server-summary`

Connect to IMAP and list remote folders with message counts and the date of
the most recent message.

```
pony server-summary [account]
```

| Argument | Description |
|---|---|
| `account` | Optional: only show this account |

```
pony server-summary
pony server-summary Personal
```

### Example output

```
Personal -- imap.gmail.com
  INBOX            142 messages   last: 2026-04-11
  [Gmail]/Sent Mail  89 messages  last: 2026-04-10
  [Gmail]/All Mail  847 messages  last: 2026-04-11
```

---

## `pony local-summary`

Show the state of local mirrors, the index DB, and config without connecting
to any server.

```
pony local-summary [account]
```

| Argument | Description |
|---|---|
| `account` | Optional: only show this account |

```
pony local-summary
```

---

## `pony reset`

Delete the index database and the mirrors a server can refill, giving you a
clean slate for a full re-sync. **This is destructive.** The command lists
what it will delete and asks for confirmation unless `--yes` is given. Works
even without a valid config file.

```
pony reset [--account NAME] [--yes]
```

| Flag | Description |
|---|---|
| `--account NAME` | Reset only this account: drop its index rows and mirror directory; credentials and other accounts are untouched. Named this way, a local account's mirror *is* deleted |
| `--yes` | Skip the confirmation prompt |

A **local account** (`account_type = "local"`) has no server to re-fetch
from, so its mirror is the only copy of that mail. Without `--account` the
command keeps it, says which ones it kept, and reminds you that `pony rescan`
re-indexes mail already on disk. `pony reset --account <name>` removes one on
purpose, because then it was asked for by name.

A mirror path that is not safe to delete — the data directory itself, a home
directory, a filesystem root — is **refused**: the command prints the reason,
deletes nothing, and exits with status 2, so fix `mirror.path` in the config
first.

!!! warning
    Without `--account`, the SQLite index and every server-backed mirror are
    deleted. Mail that still exists on the server is re-fetched on the next
    sync. Unsent drafts, and messages that were deleted from the server, are
    lost.

---

## `pony reindex`

Rebuild index rows from the mirror on disk, with no server and no download.
A Maildir filename ends in `,V=<uidvalidity>,U=<uid>` — the handle the
message was fetched with — so a lost or deleted index can be rebuilt from the
files that are already there, each folder's watermark included.

```
pony reindex [--account NAME]
```

| Flag | Description |
|---|---|
| `--account NAME` | Only reindex one account |

It reports how many rows it added, how many of those carried a server handle,
how many are local-only, how many existing rows were given their handle back,
and how many folder watermarks it recovered.

A file whose name carries no handle — or one from a superseded UIDVALIDITY
epoch — is indexed as **local-only**, which is exactly what makes the next
sync upload it. That is right for a message composed here and wrong for a
mirror whose filenames never carried handles, so the command says which case
it saw, and a whole folder of such rows trips the mass-upload
[safety halt](synchronization.md#safety-halts). Run `pony sync --dry-run` and
read the plan before letting a sync proceed.

An mbox mirror cannot carry handles at all — an mbox key is a position — so
reindexing one produces local-only rows throughout.

---

## `pony rescan`

Re-project every indexed message from local mirror bytes — refreshes cached
fields (sender, recipients, subject, body preview, attachment flag,
received-at) without re-downloading from IMAP. Folder sync state is
preserved.

```
pony rescan [--account NAME] [--force]
```

| Flag | Description |
|---|---|
| `--account NAME` | Only rescan one account (matches both IMAP-backed and local-mirror accounts) |
| `--force` | Re-upsert every indexed message even when the projection appears unchanged |

Useful after a Pony upgrade that changes how messages are projected, or when
a mirror has been touched out-of-band.

---

## `pony config edit`

Open the config file in your editor (`$EDITOR`, `$VISUAL`, or the platform
default). If no config file exists yet, one is created from the sample config.

```
pony config edit
pony config
```

---

## `pony account add`

Print an annotated TOML template for a new account. If stdin is a terminal,
prompts interactively for account details (email, IMAP/SMTP servers,
credentials) and appends the account to `config.toml`. Server hostnames are
guessed from the email domain.

```
pony account add [name]
```

!!! tip "First-run detection"
    If you run `pony tui` or `pony sync` without a config file, Pony offers
    to launch this wizard automatically.

---

## `pony account test`

Connect to an account's IMAP server and verify the credentials work. Prints
the server greeting on success or the IMAP error on failure. Read-only —
no mail is fetched.

```
pony account test <name>
```

---

## `pony account set-password`

Re-prompt for a password and store the new encrypted blob in the SQLite index.
Use this after a password change or to rotate credentials. Only applies to
accounts with `credentials_source = "encrypted"`.

```
pony account set-password <name>
```

```
pony account set-password Personal
# Password for Personal:
```

---

## `pony contacts`

Open the interactive contacts browser. This is a standalone TUI for browsing,
searching, editing, merging, and deleting contacts.

```
pony contacts
pony contacts browse
```

See the [Contacts](contacts.md) page for keybindings and editor details.

---

## `pony contacts search`

Search the contacts store by name, alias, or email address.

```
pony contacts search <prefix> [--limit N]
```

| Argument | Description |
|---|---|
| `prefix` | Name, alias, or email fragment to search for |
| `--limit` | Maximum number of results (default: 20) |

```
pony contacts search alice
pony contacts search "@example.com" --limit 50
```

### Example output

```
  Alice Smith  <alice@example.com>  (seen 47x)
  Alice Jones  <alice.jones@corp.example.com, aj@home.net>  (seen 12x)  aka AJ
```

---

## `pony contacts show`

Display the full record for a contact identified by email address.

```
pony contacts show <email>
```

```
pony contacts show alice@example.com
```

---

## `pony contacts export`

Write the contacts database to a BBDB v3 file.

```
pony contacts export [path]
```

If `path` is omitted, writes to `<data_dir>/contacts.bbdb`.

---

## `pony contacts import`

Read a BBDB v3 file into the contacts database with smart merge (match by
email, combine emails/aliases, prefer richer name/org/notes).

```
pony contacts import [path]
```

If `path` is omitted, reads from the `bbdb_path` config setting.

---

## `pony fixture-ingest`

Ingest a small set of deterministic fixture messages into the index. Intended
for development and testing, not regular use.

```
pony fixture-ingest
```

See the [Contacts](contacts.md) page for more details.

---

## `pony folder list`

List every indexed folder for one account (or all accounts) with message
counts and the last-sync timestamp.

```
pony folder list [account]
```

---

## `pony folder dedup`

Find duplicate copies of the same message in one folder and mark the extras
for deletion.

```
pony folder dedup <account> <folder> [--apply]
```

Two rows are duplicates only when they share a `Message-ID` **and** their
stored copies are byte-identical. The header alone does not settle it —
resends and mailing-list copies repeat a `Message-ID` routinely — so a group
whose copies differ is reported and left untouched, as is any row whose mirror
file cannot be read. Where one `Message-ID` covers several distinct messages,
each set of identical copies is collapsed on its own.

In each confirmed group the copy with the most informative flag set is kept
(answered beats flagged, flagged beats plain) and the rest are deleted. What
that means depends on the account:

- **With an IMAP side** the row is marked `TRASHED`. The next `pony sync`
  expunges it from the server; locally it stays recoverable until
  `trash_retention_days` expires.
- **With none** there is no sync to carry the deletion out, so the index row
  and the mirror copy both go at once. On an mbox mirror the copy becomes a
  tombstone and [`pony folder compact`](#pony-folder-compact) reclaims the
  space it held.

Copies are named by UID where there is one. A local account's rows never carry
one — nothing assigns it — so there they are named by storage key, which for an
mbox is the message's position in the file.

Without `--apply` the command is a dry-run and prints the plan. With
`--apply` it prints the plan and then requires the exact number of messages
to be typed back:

```
About to trash 12 message(s) in 5 group(s) from Work/Archive.
The next `pony sync` expunges them from the server.  They stay recoverable
locally until trash retention expires.
Type 12 to confirm, anything else to abort:
```

Anything else aborts without writing. The command also refuses to act when
stdin is not a terminal, so it cannot delete mail from a script or a pipe.

---

## `pony folder compact`

Reclaim the space deleted messages still hold in an mbox mirror.

```
pony folder compact <account> [folder]
```

With no folder named, every folder of the account is compacted. A Maildir
mirror has nothing to reclaim — a deletion there removes the file — and the
command says so and exits.

An mbox storage key is the message's ordinal position in the file, so deleting
marks the message rather than removing it: a removal would shift every key
after it, silently, on the next open. The space is reclaimed here instead. The
mirror reports where each surviving message moved and the index is remapped in
the same transaction, so the numbering never changes beneath a row.

```
Archives.2025: 17499 message(s) kept, 17499 row(s) remapped, 412.7 MB reclaimed.

Compacted 1 folder(s), 412.7 MB reclaimed.
```

Folders with nothing to reclaim are not listed. Until this command the only
thing that ever reclaimed an mbox was the retention sweep inside
[`pony sync`](#pony-sync), which an account with no server side never runs —
so such a mirror only ever grew.

---

## `pony message get`

Print the index metadata for a single message identified by its
`Message-ID`. When the mirror holds the bytes the output also lists every
attachment as `[index]  filename  content-type  size`.

```
pony message get <account> <folder> <message-id>
```

---

## `pony message body`

Print the full plain-text body of a message. HTML-only messages are
converted to plain text (style and script blocks stripped).

```
pony message body <account> <folder> <message-id>
```

---

## `pony message attachment`

Extract one attachment from a message by its 1-based index (as shown by
`pony message get`).

```
pony message attachment <account> <folder> <message-id> <index>
                       [-o PATH | --stdout] [-f]
```

| Flag | Description |
|---|---|
| `-o PATH` | Write to PATH (default: the attachment's own filename in the working directory) |
| `--stdout` | Write raw bytes to stdout; no file is created |
| `-f` / `--force` | Overwrite an existing output file |

---

## `pony config show`

Print the parsed config to stdout (also accessible via `pony config edit`'s
companion command).

```
pony config show
```

---

## `pony view`

Open a single RFC 5322 `.eml` file in the full-screen message viewer,
without touching the index or any configured account. Nested
`message/rfc822` attachments open in further viewer screens.

```
pony view archived-thread.eml
```

The subcommand can be left out when the first argument is a path to an
existing file, so a desktop file association can invoke Pony directly:

```
pony archived-thread.eml
```

Both forms are identical. Global flags still go before the filename
(`pony --theme nord view message.eml`).

### Converting to PDF

`--pdf` converts instead of opening anything, so it works over a whole
directory and from a script:

```
pony view --pdf archived-thread.eml
pony view --pdf *.eml
pony view --pdf --out-dir ~/pdfs *.eml
```

| Flag | Meaning |
|---|---|
| `--pdf` | Convert rather than open the viewer. Several files are allowed. |
| `--out-dir DIR` | Where to write. Created if missing. Default: beside each input. |

`report.eml` becomes `report.pdf`. An existing file is never replaced —
the name gains `-1`, `-2`… the same way saving an attachment twice does.

The rendering is the one ++ctrl+p++ produces in the viewer: the message
becomes the self-contained HTML of the browser view, and an external
converter turns that into a PDF. Pony bundles no PDF engine and uses the
first of these it finds on `PATH`:

| Converter | Notes |
|---|---|
| `chromium` / `google-chrome` | Best fidelity for HTML mail |
| `wkhtmltopdf` | |
| `weasyprint` | |
| `libreoffice` / `soffice` | Most likely to be installed already |

With none of them installed the command stops and names them, rather
than working through the list of files to no effect. A file that is
unreadable or that the converter rejects is reported on its own and the
rest still run; the exit status is 1 if any failed, which is what makes
`pony view --pdf *.eml` safe to put in a script.

---

## `pony mcp`

Run the Model Context Protocol server. Behaviour switches automatically:
when `pony tui` is running, `pony mcp` reads the per-session token from
the TUI's state file and bridges stdio↔TCP to the running TUI; otherwise
it serves stdio directly with its own SQLite handle. Read-only.

```
pony mcp
```

See the [MCP Server](mcp-server.md) page for client setup and the tool
reference.

---

## `pony docs`

Open the Pony Express documentation in the default browser. Uses the docs
bundled inside the binary when available; otherwise falls back to the
online site.

```
pony docs
```
