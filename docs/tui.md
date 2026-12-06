---
title: Terminal UI
---

# Terminal UI

Launch the TUI with `pony tui`. Press ++shift+q++ to quit at any time;
++q++ closes whatever is in front of you — a preview, a dialog, a search —
without leaving the program. ++f2++ switches between the mail reader and
the [calendar](calendar.md).

![Pony Express main screen](assets/main-screen.png)

The same reader is served over HTTP by `pony web`, with the same keys
and the same operations, for the machine you are not sitting at — see
[Browser Interface](web.md).

## Layout

The TUI is a three-pane layout. All accounts are visible simultaneously; the
folder list on the left is collapsible per account.

```
 Pony Express                                                           Mail
+------------------------+-----------------------------------------------------+
| > Personal             |  From              Subject               Date    Sz  |
|   > INBOX  (3 unread)  | --------------------------------------------------- |
|     Sent Mail          | * Alice Smith      Re: Project update    Apr 11   4K |
|     Drafts             |   Bob Jones        Meeting tomorrow      Apr 10   2K |
|     Archive            |   no-reply@ex.com  Your order shipped    Apr 09   8K |
|                        |                                                      |
| > Work                 | --------------------------------------------------- |
|   > INBOX (12 unread)  |  From:    Alice Smith <alice@example.com>            |
|     Sent Items         |  To:      jane@example.com                           |
|     Projects           |  Date:    Sat, 11 Apr 2026 14:32 +0200              |
|     Projects/Alpha     |  Subject: Re: Project update                         |
|     Archive            |                                                      |
|                        |  Hi Jane,                                            |
| > Archive              |                                                      |
|   > INBOX  (0 unread)  |  Thanks for the update! The timeline looks good.     |
|     2024               |  I'll book the conference room for Tuesday.          |
|     2025               |                                                      |
|                        |  Best,                                               |
|                        |  Alice                                               |
+------------------------+-----------------------------------------------------+
 Q Quit  g Get mail  c Compose  r Reply  f Forward  D Trash  B Contacts
```

| Pane | Description |
|---|---|
| **Left** | Folder list grouped by account, with unread counts. Selecting a folder loads its messages in the top-right pane. |
| **Top-right** | Message list for the selected folder, sorted newest-first. An unread indicator appears in the icon column. |
| **Bottom-right** | Message preview. Renders `text/plain`, rejoining the soft line breaks of a `format=flowed` sender; HTML-only messages have `<style>`, `<script>`, and tags stripped for a clean reading experience. |

### Screen-specific keybindings

Each screen in the TUI shows only its own relevant keybindings in the footer
bar. Mail-reader bindings (sync, compose, flags) appear only in the main
reader. The contacts browser and compose screens show only their own
keybindings, so pressing mail keys like `g` or `D` inside the contacts browser
does nothing.

---

## Navigation

### Folder pane

| Key | Action |
|---|---|
| ++n++ | Move to next folder |
| ++p++ | Move to previous folder |
| ++shift+n++ | Jump to next account's INBOX |
| ++shift+p++ | Jump to previous account's INBOX |
| ++shift+g++ | Goto-folder dialog: fuzzy-search every account/folder pair |
| ++f1++ | Show the keybinding cheatsheet (centered modal) |
| ++ctrl+left++ / ++ctrl+right++ | Narrow / widen the folder pane |
| ++ctrl+up++ / ++ctrl+down++ | Shrink / grow the message list |
| ++f2++ | Switch between mail and the calendar |
| ++f3++ | Sync both mail and the calendar |

### Message list

| Key | Action |
|---|---|
| ++n++ | Move to next message |
| ++p++ | Move to previous message |
| ++less++ | Jump to first message |
| ++greater++ | Jump to last message |
| ++m++ | Mark the current row and move down (marked rows become the target of flag, move and copy actions) |
| ++shift+down++ / ++shift+up++ | Mark and move without leaving the keyboard home row |
| ++shift+end++ / ++shift+home++ | Mark every row from here to the end of the list, or back to its start |
| ++enter++ | Open message in the preview pane |

### Message preview

When the message view is focused (after opening a message):

| Key | Action |
|---|---|
| ++q++ / ++escape++ | Close preview, return focus to message list |
| ++n++ | Load next message |
| ++p++ | Load previous message |
| ++space++ / ++page-down++ | Scroll down one page (or advance to next unread at bottom) |
| ++less++ | Scroll to top |
| ++greater++ | Scroll to bottom |
| ++i++ | Answer the invitation on this message |

### How the body is wrapped

A sender that declares `text/plain; format=flowed` (RFC 3676) has wrapped
its own paragraphs to its own width and marked every break it made with a
trailing space. Pony undoes those breaks, so the paragraph wraps to your
pane instead of to the sender's window, and a quoted block reads as
paragraphs rather than as a hard-wrapped slab. Thunderbird, Apple Mail and
Roundcube all send this, so it is most plain-text mail.

Three details of the standard that are visible if they go wrong:

- `DelSp=Yes` says the trailing space is the break marker and nothing
  else, so it is dropped when the lines are rejoined — a sender that
  means a word gap writes two spaces. `DelSp=No` keeps it.
- A sender adds one space in front of any line that would otherwise begin
  with a space, a `>` or `From `; Pony removes exactly that one, which is
  what keeps a right-aligned header block aligned.
- `--` followed by a space is the signature separator and is never
  rejoined, so you can still see where a message ends.

A message that does **not** declare the parameter is left exactly as it
arrived. Nothing is guessed: a sender who wrapped a table, a code block
or a poem on purpose said so by staying silent.

### HTML pasted into a plain-text message

People paste HTML into plain text, and an institutional signature block
is the usual way it arrives — a layout table of logos and links dropped
at the bottom of a message that is otherwise prose and quoted replies.

Pony reads such a block **as HTML, where it stands**, and leaves every
byte around it alone. That is what keeps the paragraphs, the `>` quote
markers and the sender's own column alignment, while the block itself
comes out as the contact details it was always meant to show instead of
tags and kilobytes of base64. A message whose text is markup from end to
end is one such block and is read entire, which is the mislabelled-`text/plain`
case some senders produce.

The decision is made per block, not per message, because a message like
the one above is genuinely both things — judging it either way as a whole
is wrong about one half of it.

A block counts as markup when its tags are actually *used*: a closing tag
that matches an opener, a stray closing tag, an attribute, or a comment.
Counting tags would not do, since

```
Use the <table> element for layout, not <div> soup.
```

carries as many as `<span>Madrid</span>`. That sentence is left exactly
as written, and so are `a < b`, `<https://example.test>` and the
`<someone@example.test>` in a forwarded header block — the scanner knows
tag names, so an address in angle brackets is never mistaken for one.

A separate `text/html` part is a different case and needs a key: see
++shift+w++ under [Reading attachments](#reading-attachments).

### Who the message is from

The `From` line carries one character — a padlock:

```
 From:    Alice Smith <alice@example.com>  🔒
```

| Glyph | Means |
|---|---|
| 🔒 | The domain in `From` is the domain that signed the message |
| 🔓 | Nobody signed it as that domain, or no server said |
| ⚠️ | The server checked and the message did not pass |

Click it, or press ++l++, and a panel says which of those it is, what it
does *not* mean, and what the server actually reported.

That panel matters more than the glyph. A shut padlock is read as
"safe", and it does not mean that: it means the message really is from
the domain it claims. Anyone can authenticate mail from a domain they
own, and a convincing imitation of a bank is usually sent from a domain
the attacker owns outright. The panel says so in those words, every
time.

Pony checks nothing itself. DKIM is a signature verified against DNS,
and by the time a message is in the mirror the key may have rotated; the
server that accepted it did check, and recorded the result in an
`Authentication-Results` header. The padlock reports that, and nothing
else.

Two limits worth knowing. Only the topmost header is read: a message can
arrive carrying any number of reports the sender wrote itself, and only
the receiving server's own — the one it prepended — is worth anything.
And `spf=pass` on its own is not treated as a pass, because SPF
authenticates the envelope sender rather than the `From` header a reader
is looking at, and the two differ for every mailing list.

The browser front end shows the same padlock, as a panel that opens in
place; so does the page ++w++ opens and the PDF ++ctrl+p++ prints.

### Links in the body

A link in a message is clickable, with a token after it saying which
kind it is: 🌐↗ for a web address, ✉ for one you can write to. The
words the message shows are part of the link — clicking them is the
same as clicking the token.

Either kind opens a small dialog first, showing where the link actually
goes:

| Key | Action |
|---|---|
| ++o++ | Open a web link in a browser |
| ++c++ | Compose to an address |
| ++y++ | Copy it to the clipboard |
| ++escape++ | Do neither |

The dialog is not ceremony. The words an anchor shows and the place it
goes are chosen separately by whoever sent the message, so
`<a href="mailto:billing@elsewhere.test">accounts@yourbank.test</a>`
reads as one address and writes to another; the dialog is where you see
which. For an address it also means a stray click cannot replace the
message you are reading with a composer.

An address opens Pony's own composer, never the system's `mailto:`
handler — that would be whatever the desktop has registered, which is
not the mail program you are reading in. The browser front end does the
same, as a link to its compose page.

A URL printed inside a link's own text stays text. The message has one
link there, and where it goes is the link's target, not the address the
sender chose to print.

---

## The calendar

++f2++ puts the agenda in front of the mail reader; ++f2++ again brings the
mail back, with the folder, cursor row and scroll position exactly as they
were. It is one program: the same process, the same configuration file, and
one place reminders and new mail are announced.

![The agenda](assets/calendar.png)

[Calendar](calendar.md) is the manual for that half: accounts, the four
views, creating and editing events, reminders, invitations and its own
keyboard reference. What follows here is only how the two halves meet.

Without a `[calendar]` table in `config.toml`, ++f2++ says so and nothing
else changes. See [Configuration](configuration.md#calendar) for the
settings and `pony calendar --help` for the command-line side.

While the mail reader is open, the header carries the next event beside the
open folder:

```
 Pony Express — work/INBOX  Next: 10:45 Team standup
```

While the agenda is open, its title row carries the unread mail count beside
the sync countdown:

```
 Grid · 2026-10-05 – 2026-10-08              Mail: 2 unread   ◷ 59:30
```

Neither line appears when there is nothing to say.

### Reminders and new mail

A calendar reminder falling due is announced wherever you are — in the
agenda or in the middle of reading mail — as a toast, a terminal bell and a
desktop notification. The notification is asked for through the terminal
(OSC 777), which is what makes it arrive on the machine you are looking at
rather than on the far end of an SSH session; terminals without support
ignore it.

Mail that a sync has just fetched is announced the same way, but only while
the agenda is in front of you: the mail reader already reports its own sync
results, and a second toast saying the same thing would be noise.

The calendar keeps syncing in the background while you read mail, on its
own thread and its own interval (`[calendar]`'s
`background_sync_interval_seconds`, hourly by default), so a reminder for
something added on another device still arrives. A periodic run says
nothing unless something changed or failed. See
[Calendar → Keeping in sync](calendar.md#keeping-in-sync).

### Invitations

A message carrying an invitation shows what it proposes above its body:

```
 Invitation: Design review
   When: Wed 07 Oct 2026 10:10 - 11:10
   Where: Room 3
   Organizer: bob@example.com
   Attendees: you@example.com, ana@example.com
   i — accept, decline or add to the calendar
```

![An invitation in the reader](assets/invitation.png)

++i++ opens a dialog that asks which calendar it goes in and what the
organizer is told — ++a++ accept, ++t++ tentative, ++d++ decline, or *add
only* to file it without answering. Accepting files the event and then mails
a reply; the two are reported separately, so an event that was filed but
whose reply could not be sent says so rather than claiming success.

![Answering an invitation](assets/invitation-dialog.png)

A cancellation (`METHOD:CANCEL`) removes the event instead, and a re-sent
invitation updates the one already filed.

Going the other way, saving an event that has attendees mails it to them as
an invitation. The event is saved first, so a send failure never costs you
the event. Attendee addresses complete from the same contact index the
composer uses.

---

## Flag operations

Flag changes are applied immediately to the local index and pushed to the
server on the next sync. They are also written onto the message in the local
mirror — as the filename suffix for Maildir, as the `Status` / `X-Status`
headers for mbox — so another mail client reading the same tree sees the same
read, flagged and answered state.

| Key | Action |
|---|---|
| ++u++ | Mark current message as unread |
| ++shift+c++ | Mark every message in the current folder as read |
| ++exclam++ | Toggle the starred/flagged flag |
| ++shift+d++ | Delete: move into the account's `trash_folder` (local move; pushed to the server on next sync). Pressed *inside* that folder it deletes permanently, and asks first |
| ++shift+a++ | Archive to the account's `archive_folder` (local move; pushed to server on next sync) |
| ++shift+y++ | Copy the current message to another folder |
| ++shift+m++ | Move the current message to another folder |
| ++shift+f++ | Create a new folder in the current account's local mirror (server-side `CREATE` issued on next sync) |
| ++shift+f8++ | Dedupe the current folder: trash redundant copies after typing the count back |
| ++s++ | Save the message as it arrived — one `.eml` in the downloads directory |
| ++shift+s++ | Save chosen parts of the message (`0` it, `T` its text, `1..N` its attachments) |
| ++ctrl+p++ | Print the message to PDF (needs an external converter) |

Opening a message marks it read; there is no separate key for that.

!!! info "Trash vs. delete"
    **`D` is a move, not an expunge.** The message goes into the account's
    `trash_folder` — `Trash` unless the account names another — exactly as
    `A` moves it into `archive_folder`: immediately in the mirror and the
    index, then `UID MOVE` on the server at the next sync. It is still on
    the server, still readable, and `M` moves it back out.

    Two things, and only two, delete a message for good:

    - **`D` pressed while you are in the trash folder**, which asks for
      confirmation first and then expunges.
    - **Retention.** Mail that has sat in the trash folder for
      `trash_retention_days` (default 30) is expunged from the server and
      dropped from the mirror automatically. The clock starts when the
      message arrived there, so mail you filed into that folder yourself
      is never reaped.

    In a read-only folder, `D` is refused — the move could not be pushed,
    and the message would come straight back.

    The trash folder has to be one the account syncs. If your
    `[accounts.folders]` `exclude` list matches it, `D` refuses rather
    than strand the message locally while the server keeps it in place.

!!! info "Archive"
    `A` requires `archive_folder = "..."` on the account. The selected message
    moves into that folder immediately in the mirror and the index; the next
    sync executes `UID MOVE` on the server (or `COPY` + `EXPUNGE` on servers
    that don't support RFC 6851). Archiving is refused when the source or
    target folder is read-only or excluded from sync.

!!! info "Dedupe a folder"
    ++shift+f8++ looks for messages held more than once in the current
    folder — a shared `Message-ID` *and* byte-identical copies, since resends
    and list copies repeat a `Message-ID` legitimately. The copy with the most
    informative flag set is kept and the rest are deleted — marked trashed for
    the next sync to expunge on an account with a server, and removed outright
    on one without, where no sync would ever come for them.

    The prompt names the number of messages and that number has to be typed
    back; anything else cancels. [`pony folder dedup`](cli.md#pony-folder-dedup)
    applies the same rule and the same confirmation from the command line.

    The key is deliberately awkward to reach, and deliberately a function key:
    terminal emulators claim most `Ctrl+Shift+<letter>` combinations for
    themselves — Windows Terminal alone takes `Ctrl+Shift+D` for Duplicate Tab
    — and terminals without the kitty keyboard protocol cannot even encode
    them, reporting plain `Ctrl+<letter>` instead.

!!! info "New folder"
    `N` opens a one-line input for a folder name. The folder is created
    immediately in the account's local mirror (Maildir directory or mbox
    file). For IMAP accounts the next sync compares local mirror folders
    against server folders and issues `IMAP CREATE` for any folder that
    exists only locally, so the freshly-created folder appears on the
    server too. For local accounts the folder is created locally only —
    there is nothing to push.

---

## Sync from the TUI

Press ++g++ to start a sync without leaving the TUI.

1. Pony computes the sync plan, showing a progress bar during the planning
   phase as it scans each folder:

    ```
    +------------------ Planning sync... ------------------+
    | Scanning Personal/INBOX...                           |
    | [==================>                   ]  45%         |
    +------------------------------------------------------+
    ```

2. Once planning completes, a confirmation screen shows the plan:

    ```
    +------------------- Sync Plan -----------------------+
    | Personal / INBOX       3 new, 1 flag update          |
    | Personal / Archive     0 new, 0 flag updates         |
    | Work / INBOX          12 new, 2 deleted, 4 flags     |
    | Work / Projects        1 new                         |
    |                                                      |
    |  [Proceed]   [Cancel]                                |
    +------------------------------------------------------+
    ```

3. Choose **Proceed** to apply the plan. A progress bar tracks execution.
   After the sync completes, the folder list and message list refresh
   automatically.

Press ++ctrl+g++ to start a background sync immediately. This path shows no
confirmation screen and shows a spinner on the Folders panel title while it
runs. With nobody to ask, it applies a mass deletion (C-6) and holds back
only a folder whose plan would upload a large share of it (C-7) — which then
stays unsynced until a plan is confirmed with ++g++ (see [Mail Synchronization →
Safety halts](synchronization.md#safety-halts)). It also arms or restarts
the periodic background-sync timer, so the next background run happens after
`background_sync_interval_seconds`.

Set `background_sync_enabled = true` to arm that periodic timer as soon as the
TUI starts, without waiting for the first ++ctrl+g++.

++ctrl+g++ syncs the half in front of you: mail in the reader, the calendar in
the agenda. ++f3++ syncs **both**, from either, and arms or restarts both
cadences. It is a function key because no terminal without the kitty keyboard
protocol can encode `ctrl+shift+g` — such a terminal reports plain ++ctrl+g++,
so the binding would fire on the wrong press. In the browser the chrome's
**Sync all** button beside **Sync** is the same thing, which is how a phone
reaches it.

---

## Search

Press ++slash++ from anywhere in the main reader to open the search dialog.
Results replace the message list, with the active query shown in the panel
title:

![Search results](assets/search.png)

```
+----------------------------------------------------------------------+
|  Search: from:alice subject:project                                  |
|                                             [Search]   [Cancel]      |
+----------------------------------------------------------------------+
```

Results replace the current message list. The search is scoped to the
selected folder if a folder is highlighted, or account-wide if an account
node is selected.

Press ++q++ in the message list to exit search and reload the original folder.
If a result is open in the reader, the first ++q++ closes it and keeps the
results; press it again to exit search.

### Query syntax

| Token | Matches |
|---|---|
| `word` | Body containing *word* (case-insensitive by default) |
| `from:alice` | From address |
| `to:bob` | To address |
| `cc:carol` | Cc address |
| `subject:hello` | Subject |
| `body:text` | Body (explicit prefix) |
| `"quoted phrase"` | Exact phrase |

---

## Compose, reply, and forward

| Key | Action |
|---|---|
| ++c++ | Open the composer for a new message |
| ++r++ | Reply to the current message (top-post, quotes original, threaded) |
| ++shift+r++ | Reply to everyone the message reached, minus your own address |
| ++f++ | Forward the current message (attached as a `.eml` named after its subject) |
| ++e++ | Reopen the current message as a draft for editing |
| ++shift+b++ | Open the contacts browser |

See the [Composer](composer.md) page for the full composer reference and the
[Contacts](contacts.md) page for the browser and editor reference.

---

## Reading attachments

Attachments are listed between the header block and the message body:

```
  From:    bob@example.com
  Subject: Q1 Report

  Attachments:
     [1] q1-report.pdf          (342 KB)
     [2] supporting-data.xlsx   ( 89 KB)

  Hi Jane, please find the Q1 report attached...
```

| Key | Action |
|---|---|
A message's parts are numbered in one place, and every key, prompt and
URL reads that numbering: **++0++ is the message as it arrived**, ++t++
is its body as text with no HTML in it, and ++1++..++n++ are its
attachments.

| Key | Action |
|---|---|
| ++1++ / ++2++ / ++3++ | Open attachment 1, 2, or 3 in the default application |
| ++0++ | Open the whole message — the `.eml` as it arrived |
| ++t++ | Open the body as text |
| ++ctrl+1++ / ++ctrl+2++ / ++ctrl+3++ | Save attachment 1, 2, or 3 to `~/Downloads` |
| ++ctrl+0++ | Save the whole message as an `.eml` |
| ++ctrl+t++ | Save the body as a `.txt` |
| ++shift+o++ | Ask which part to open, listing them with sizes; ++asterisk++ opens every one |
| ++shift+s++ | Ask which part to save, same list and same ++asterisk++ |
| ++w++ | Open the full raw message as HTML in the default browser |
| ++shift+w++ | Read the body from the message's `text/html` part instead, here in the pane; press it again to come back |

!!! tip
    The ++w++ (web view) key serves the message's own HTML over loopback and
    opens it in your default browser — nothing is written to disk. Useful for
    HTML-heavy newsletters that the plain-text renderer does not do justice.

!!! tip "When the plain-text part is not the message"
    Some senders fill `text/plain` with a stub — "this message requires an
    HTML-capable reader", a tracking line, a *view in your browser* link — and
    write the message itself into `text/html`. Nothing about such a part is
    malformed, so Pony cannot tell it from a short message and shows it as it
    is. ++shift+w++ is how you say otherwise: it reads the same body from the
    HTML part, as text, in the pane you are already in. The pane labels itself
    *HTML part* while it does, and the choice lasts for that one message —
    every other message opens with its own best body, because a real plain
    part keeps the line breaks and quote markers that the HTML stripper
    cannot.

    Markup *pasted into* an otherwise plain message needs no key: it is read
    where it stands (see [HTML pasted into a plain-text
    message](#html-pasted-into-a-plain-text-message)).

    The browser front end has the same key, and a **HTML body** link beside
    **HTML version** for a reader with no keyboard.

---

## Contacts harvest

Press ++shift+h++ to harvest contact addresses from all messages currently loaded in
the message list into the contacts store. This is a one-time backfill; new
messages are harvested automatically as they are indexed during sync.

See the [Contacts](contacts.md) page for details.

---

## Log file

The TUI redirects all log output to `<state_dir>/logs/pony-tui.log` using a
rotating file handler. No log messages appear in the terminal while the TUI is
running. Run `pony tui --debug` (via `pony --debug tui`) to include DEBUG-level
entries in the log.
