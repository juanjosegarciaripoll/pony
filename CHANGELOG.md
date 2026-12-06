# Changelog

All notable changes to Pony Express are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [2.0.0]
### Upgrading

**The configuration file is version 3, and it says where its data goes.**
Put `config_version = 3` at the top and add the two keys that are now
required:

- `data_dir`, an absolute path. The index, the logs and the calendar's
  data live under it, and a relative `mirror.path` resolves under it.
  A config that omits it is refused rather than guessed at; the
  platform-convention directory is what a run with no loadable config
  uses — `pony doctor`, `pony config edit`, `pony reset` on a fresh
  install.
- `profile`, the name this config claims that directory under. Pony
  writes `<data_dir>/profile.toml` on first use and afterwards refuses
  any config declaring a different profile for that directory, so two
  configs share a data directory only by saying the same name. The
  check is per directory and not per name: the same profile with two
  different `data_dir` values is two directories, each with its own
  stamp.

`pony doctor` prints the paths a run will use, which is the quickest way
to see whether a converted file points where you meant it to.

**`PONY_ROOT` relocates everything a run writes.** With it set, every
directory — the one `data_dir` names included, absolute or not — is
re-rooted underneath it, which is how a scratch or sandboxed run stays
out of a real user directory. Unset it for ordinary use.

**`pony web` needs the `web` extra**: `pip install 'pony[web]'`, or
`uv sync --extra web` from a checkout. Without it the subcommand is the
only thing missing; everything else runs as before.

**A Maildir filename now carries the handle its message was fetched
with** — `,V=<uidvalidity>,U=<uid>`, the mbsync and Dovecot convention
— which is what lets `pony reindex` rebuild a lost index from the files
on disk, with each folder's watermark. Files already in your mirror keep
the names they have; the suffix appears on messages written from here
on. So `pony reindex` over a mirror from an earlier version indexes its
messages as local-only, which is what the next sync would upload: the
command says so, and a whole folder of them trips the mass-upload safety
halt. Run `pony sync --dry-run` and read the plan before letting a sync
proceed on a freshly reindexed mirror.

**The index schema is version 4, and it upgrades itself.** Opening a
version 2 or 3 index with this release migrates it in place, inside one
transaction: the `messages` table loses the per-message `uid_validity`
column and renames `body_preview` to `body_text`. Nothing is lost —
the column had no reader, and the UID epoch a sync compares against the
server is the folder's, in `folder_sync_state`, with a second copy in
each mirror filename. The search index is rebuilt on the way through,
because the rename replaces it. An index older than version 2 is still
refused and pointed at the export-then-reset flow.

**`pony reset` keeps a local account's mirror.** A local account has no
server to re-fetch from — its mirror *is* the mail — so "delete it all
and re-sync" has nothing to re-sync from and the directory is left
alone, named in the output as kept. `pony reset --account <name>` still
removes it, because then it was asked for by name. The reset also clears
the scan cache, so `pony rescan` sees the mail that is still on disk;
without that a kept mirror came back indexed by nothing.

**`include`, `exclude` and `read_only` mean one thing in both halves.**
The mail accounts' `[accounts.folders]` and the calendar accounts'
three lists had grown opposite rules for the same three keys. There is
one rule now, for folder names and calendar names alike:

- `exclude` takes a name out of the sync.
- `include` is the **exception** to `exclude`, never a whitelist. A
  name no list mentions is synced, so an empty `include` means "no
  exceptions" and not "nothing", and `include` on its own narrows
  nothing. To sync only a chosen set, exclude everything and name the
  set: `exclude = [".*"]` beside `include = ["INBOX", "Archive/.*"]`.
- `read_only` only marks — it says a name is synced server-to-local
  only, and no longer rescues one from `exclude`.
- `"*"` is accepted everywhere as a shorthand for `".*"`.

Two file shapes change meaning, and **both are refused at load with the
line to add** rather than reinterpreted:

- a `[[calendar.accounts]]` whose `include` names a calendar with no
  `exclude` beside it. Read as a whitelist that synced those calendars;
  read as an exception, it would sync every calendar on the server. Add
  `exclude = [".*"]` to keep the old scope, or drop `include` to sync
  them all on purpose. The reverse shape is a fix rather than a break:
  a calendar account with `exclude = [".*"]` beside an `include` list
  synced *nothing* and reported "none matched" on every run, and now
  syncs what `include` names.
- an `[accounts.folders]` whose `read_only` pattern a catch-all
  `exclude` swallows with no `include` to keep it. The folder used to
  be rescued by `read_only` and synced; it would now be out of scope.
  Add the same pattern to `include`.

A `read_only` list beside a narrow `exclude` — `exclude = ["Spam",
"Trash"]` with `read_only = ["Sent"]` — is untouched, and so is
`include = [".*"]`, which is what `pony calendar account add` writes.

### Added

- **`pony folder compact` reclaims the space deleted messages hold in an
  mbox mirror.** An mbox storage key is the message's ordinal position,
  so deleting marks the message and leaves it in the file — a removal
  would shift every key after it. Something has to come back for the
  space, and the only thing that ever did was the retention sweep inside
  a sync, which an account with no server side never runs. Such a mirror
  therefore only ever grew, and a deduplication of it freed nothing at
  all. The command takes an account and optionally one folder, reports
  what each folder reclaimed, and remaps the index in the same
  transaction so the numbering never changes beneath a row.
- **`format=flowed` plain text is wrapped to your pane, not the sender's.**
  RFC 3676 lets a sender wrap its own paragraphs and mark each break it
  made with a trailing space; Pony ignored the parameter, so a paragraph
  arrived broken at the sender's width, mid-sentence, and a quoted block
  read as a hard-wrapped slab. Those breaks are now undone, including
  `DelSp=Yes` (the marker space is dropped rather than kept as a word
  gap), the sender's space-stuffing (exactly one leading space removed,
  which is what keeps a right-aligned header block aligned) and quote
  depth (a reply never flows into the text it quotes). Thunderbird, Apple
  Mail and Roundcube all send this, so it is most plain-text mail. A
  message that does not declare the parameter is left exactly as it
  arrived — a sender who wrapped a table or a poem on purpose said so by
  staying silent.

- **A refresh token the provider replaces is kept.** RFC 6749 §6 lets a
  token endpoint return a new refresh token alongside the access token,
  and where it does the old one may stop working at once. Pony read only
  the access token out of that response, so the next refresh — an hour
  later, after a session that worked — was rejected as `invalid_grant`
  and the account had to be authorized again by hand. A refreshed token
  is also written to the store immediately rather than at the end of a
  successful sync pass, so a run that fails afterwards no longer throws
  it away. Refreshes, rejections and re-authorizations are logged, which
  is what separates a provider-side expiry from anything of ours: see
  the note under *Google, and anything else that wants OAuth* in the
  calendar guide.

- **An OAuth login nobody finished no longer costs the stored tokens.**
  Re-running the consent flow after a rejected refresh token deleted the
  token file before opening the browser, so a loopback flow that timed
  out — five minutes, or a tab closed — left the account with no tokens
  at all and the next run demanding another login. Neither authorizer
  reads that file, so there was nothing to clear it for; the new tokens
  now replace the old ones only once they arrive.

- **An account whose sync failed says so in the log.** The reason was
  recorded in the result and shown as a notice, which lives as long as
  the screen it is drawn on. A run where one account failed while nobody
  was watching left a log that stopped dead after `sync account <name>`
  and gave no reason at all — the only evidence there is, hours later,
  for why one account quietly stopped syncing.

- **++shift+w++ reads a message from its HTML part.** Some senders leave
  nothing in `text/plain`: a stub telling you to use an HTML-capable
  reader, a tracking line, a *view this in your browser* link — with the
  message itself in `text/html`. Nothing about such a part is malformed,
  so no rule can separate it from a short message, and guessing would
  cost the common case its line breaks and quote markers, which the HTML
  stripper cannot keep. So it is a key: ++shift+w++ reads the same body
  from the HTML part, as text, in the pane you are already in, and
  again comes back. The pane labels itself *HTML part* while it does,
  and the choice is per message — the next one opens with its own best
  body. Beside ++w++, which hands that same part to a browser. The
  viewer for a saved or attached `.eml` has the key too, and the browser
  front end has both the key and an **HTML body** link beside **HTML
  version**, with the state in the address so a reload or the back
  button lands where you were. Markup *pasted into* an otherwise plain
  message still needs no key: it is read where it stands.

- **++shift+end++ and ++shift+home++ mark a run of messages.** ++m++ and
  ++shift+down++ mark one row per press, which is a long way through a
  folder; these mark every row from the cursor to the end of the list, or
  back to its start, and leave the cursor there. A range *adds* marks
  rather than toggling them, so sweeping the rest of a folder does not
  depend on what was marked inside it. The contacts browser gets both
  keys as well, because the two lists share one marking vocabulary, and
  the browser front end implements them too.
- **Dedupe a folder from the reader** (++shift+f8++): the duplicate rule
  `pony folder dedup` applies is now available on the folder in front of you.
  It names how many copies it would trash and requires that number to be typed
  back before writing anything, and re-checks each row as it applies, so a
  sync landing while the prompt is open cannot turn a confirmed deletion into
  a different one. Both halves share `pony/dedupe.py`, so the rule cannot
  drift between them. The key is a function key on purpose: terminals claim
  most `Ctrl+Shift+<letter>` combinations for themselves, and the ones without
  the kitty keyboard protocol cannot encode them at all.

- **Pony Express has a calendar**: CalDAV synchronisation, a local `.ics`
  mirror, a SQLite index with recurrence and alarm caches, and agenda, day,
  multi-day and month views are now part of the program rather than a second
  one beside it. ++f2++ puts the agenda in front of the mail reader and
  ++f2++ again brings the mail back, with the folder, cursor row and scroll
  position exactly as they were — the agenda is pushed over the mail screen,
  not swapped for it. One process, one terminal, one configuration file.

- **One configuration file for both halves**: mail keys stay at the top
  level, where they always were, and the calendar's own settings live under
  `[calendar]`, with `[[calendar.accounts]]` holding its CalDAV accounts.
  `use_utf8`, `editor` and `theme` are read from the top of the file unless
  `[calendar]` names its own — they describe the terminal and the user, not
  one subsystem — while `config_version` is the opposite case and stays
  singular, at the top. A file with no `[calendar]` table simply has no
  calendar configured, and ++f2++ says so. The calendar's mirror, index and
  OAuth tokens stay at the paths they already used, so an existing install
  keeps everything it had synced; only the configuration moved.

- **Reminders and new mail reach you in whichever half you are looking at**:
  both sides announce through one notification space, and the application
  renders each announcement once — a toast, the terminal bell, and a desktop
  notification asked for through the terminal (OSC 777), which is what makes
  a reminder arrive on the machine you are actually at rather than on the far
  end of an SSH session. A reminder interrupts wherever you are; mail that a
  sync has just fetched is announced only while the agenda is in front of
  you, since the mail reader already reports its own syncs and a second toast
  saying the same thing is noise. The calendar also keeps syncing while you
  read mail, because a reminder can only fire for an event the local cache
  knows about.

- **Each half shows one line about the other**: the mail reader carries the
  next event beside the open folder, and the agenda carries the unread mail
  count beside its sync countdown. Neither line appears when there is nothing
  to say.

- **An invitation in your mail becomes a calendar event**: a message carrying
  a `text/calendar` or `application/ics` part shows what it proposes above
  its body, and ++i++ opens a dialog that settles which calendar it goes in
  and what the organizer is told — accept, tentative, decline, or file it
  without answering. Filing and replying are reported separately, because an
  accepted invitation that reached the calendar but whose reply bounced is a
  very different situation from one that never landed. A `METHOD:CANCEL`
  removes the event instead, a re-sent invitation updates the one already
  filed, and a plain event export with no organizer offers only to be filed
  rather than inviting an RSVP to nobody.

- **An event with attendees mails them the invitation**: saving one posts it
  as a `METHOD:REQUEST` through the same SMTP path the composer uses. The
  event is stored before the invitation is sent, so a failure to post is
  reported as exactly that and never as a lost event, and the organizer is
  dropped from the recipients — they are the one sending. Attendee addresses
  complete from the same contact index the composer's address fields use,
  which is the point of the two halves sharing a process: an invitation goes
  to the people already in your mail.

- **`.eml` files convert to PDF from the command line**: `pony view --pdf
  report.eml` writes `report.pdf` beside it, and `pony view --pdf *.eml`
  does a directory in one go, with `--out-dir` to send the results
  somewhere else. The rendering is the one ++ctrl+p++ already produced in
  the viewer — the message becomes the self-contained HTML of the browser
  view, which an external converter turns into a PDF — but it no longer
  needs a terminal UI to reach it, so it can go in a script. An existing
  file is never replaced; the name gains `-1`, `-2`… as saving an
  attachment twice does. A missing converter stops the run and names the
  ones Pony can use, while a single unreadable or rejected file is
  reported on its own and the rest still run. The converter itself moved
  out of the TUI package, since nothing about it was ever terminal-specific.

- **`pony calendar ...` runs any calendar command**: everything after
  `calendar` belongs to the calendar's own parser, so its subcommands, flags
  and `--help` are reached verbatim, against the same configuration file.
  `pony doctor` reports on the calendar too — its accounts, index and mirror
  — so a program that is also a calendar no longer answers for only half of
  itself.

### Changed

- **The event form's times are typed, not picked off a half-hour grid.**
  Both fields were dropdowns over the forty-eight half-hour slots a day
  view draws, so an event could only begin and end on a line the grid
  draws — while the same form in the browser is a `datetime-local`
  input and has always taken any minute of the hour. They now accept
  `09:47`, and the shorthands a hand reaches for instead: `9:47`, `9.47`,
  `0947`, and a bare `9` for nine o'clock. The half hours stay one press
  away: ++up++ and ++down++ step to the next and previous slot from
  wherever the value is, so 14:17 is one press from 14:30 rather than
  twenty-nine rows down a list, and they wrap at midnight.
- **`pony sync` is wired like every other front end.** It built its own
  copy of the sync engine, with a session factory duplicating the one the
  engine makes for itself and a mirror factory that did not match the
  other callers'. Two wirings are two sets of defaults to keep in step,
  and they had already drifted. It now goes through `build_sync_service`,
  as the reader, the periodic sync and the browser always did, and a
  layering test fails on a second one.
- **++ctrl+g++ and the periodic sync now apply a mass deletion instead of
  skipping the folder.** A folder is flagged when more than a fifth of the
  messages it is known to hold have gone from the server, and an unattended
  run used to leave such a folder unsynced — but nothing on that path can
  put the question, so it stayed unsynced until somebody noticed and ran an
  interactive sync. A fifth of a folder is an afternoon of deleting mail on
  a phone, and the threshold predates trusting the sync engine. Those paths
  now apply it, which is all it ever meant: the server has already deleted
  the mail, and the local rows are trashed rather than destroyed. The paths
  that *can* ask still show the count first. The mass-upload halt is
  unchanged on every path — it writes duplicates into a mailbox other
  clients read, with no undo.
- **One rule for `include` / `exclude` / `read_only`**: `pony/scope.py`
  answers what a sync covers for both halves, where each had written
  its own reading of the same three keys and they came out opposite.
  The calendar's `doctor` asks the same object the sync does — it had a
  copy of the predicate, so it could have reported a scope the sync did
  not use. See **Upgrading** for what changes in a config file.

- **A message's parts are numbered, and `s` saves the message**: part `0`
  is the message as it arrived, part `T` is its body as text with no HTML
  in it, and `1..N` are the attachments. `s` writes part 0 — one `.eml`,
  named after the date and the subject, into the downloads directory —
  where it used to open a checklist of body-as-Markdown plus attachments
  and then a directory picker, and where the browser already downloaded
  the `.eml`. `S` and `O` prompt for parts rather than attachments alone,
  so `S` then `0` is `s`, and `*` is every part. In the open message, a
  digit opens that part and `ctrl`+digit saves it, with `t` and `ctrl+t`
  for the text; `0` used to mean *every attachment*, which was the one
  numbering in the program that did not count parts. The browser serves
  the same parts and takes the same selection; both front ends list the
  attachments alone, because every message has a part 0 and a part `T`
  and naming them on every message said nothing a reader did not know.
  The Markdown rendering of a body is no longer written by any key.
- **`pony folder dedup` asks before it deletes, and compares the bytes**: a
  shared `Message-ID` is now only a candidate — the stored copies must be
  byte-identical as well, because resends and list copies repeat a
  `Message-ID` legitimately and this command expunges mail from the server. A
  group whose copies differ, or whose mirror file cannot be read, is reported
  and left alone. `--apply` no longer writes on the strength of the flag: the
  plan is printed and the exact number of messages has to be typed back at an
  interactive prompt, and the command refuses to act at all when stdin is not
  a terminal.

- **To: is one address per row, like Cc: and Bcc:**: the three recipient
  fields now behave identically. A comma-separated list splits into one row
  per address when you leave the field or paste it — never while you are
  still typing — and a comma inside a quoted display name stays put. Leaving
  a field also drops a trailing comma and stray whitespace.
- **The × and + buttons stay beside the field they act on**: recipient and
  attachment rows no longer stretch to the terminal edge, so on a wide
  terminal the buttons sit next to the entry instead of a screen away from
  the label. Both button columns are reserved on every row — the + is hidden
  rather than removed on all but the last — so × and + keep one column each
  down the whole header, attachments included.
- **A calendar's file is stored once, not once per component**: the index
  kept a whole `.ics` file's bytes on every row it parsed out of that
  file, so a recurring event with overrides stored its file once per
  override — 49.5 MB of blob where 19 MB was distinct, on a calendar of
  12,700 events. The bytes now live in a `resources` table at the grain
  they have, one row per file, and the view `components_with_ics` joins
  them back for the queries that build a whole component. An existing
  index migrates on first open, which moves the bytes, drops the column
  and runs a single `VACUUM` to hand the pages back to the filesystem.
  One consequence beyond the space: a file rewritten through one of its
  components — adding an `EXDATE` to a master, say — can no longer leave
  the others holding the text from before.

- **A sync says which events it removed**: a calendar's log named the
  resources it fetched and counted the ones it deleted, so a run ending in
  `-9` left no way to tell whether the nine were the ones you deleted on
  the server. Every removal now logs its summary, its start as stored and
  its UID; past the first 25 in one calendar the rest are counted on a
  line of their own rather than filling the log.

### Changed

- **Deleting a message no longer destroys it.** `D` moved nothing: it
  marked the index row `TRASHED`, and the next sync — often seconds later,
  unprompted — sent `STORE \Deleted` and `UID EXPUNGE` to the server and
  deleted the mirror file. The message was then gone from the server, from
  the index and from the disk, with no confirmation asked, nothing in any
  Trash folder, and nothing in Pony able to bring it back. Only the
  server's own recovery (Exchange's Recoverable Items, Gmail's Trash)
  stood between a keystroke and permanent loss.

  `docs/synchronization.md` has carried this principle since the first
  commit: *"Nothing is permanently deleted without either explicit
  confirmation or retention expiry."* Eight lines below it, the same
  document specified the expunge. The procedure won, and the principle
  was decoration. `trash_retention_days = 30` did not help either —
  stage 2 of the documented lifecycle reads *"after server ACK **or**
  retention expiry"*, and the ACK branch always fired first, so the
  thirty days in every config file governed nothing but the case where
  the server refused to delete.

  Deleting is now a move, and the principle is true:

  - **`D` moves the message into the account's new `trash_folder`**
    (default `Trash`), exactly as `A` moves it into `archive_folder` —
    a local move, then `UID MOVE` on the server at the next sync. It
    stays on the server, stays readable, and `M` moves it back out.
  - **`D` inside the trash folder is the permanent one**, and both front
    ends ask first: a dialog in the terminal, a `Confirmation` the page
    must put in the browser.
  - **Retention finally does something.** Mail that has sat in the trash
    folder for `trash_retention_days` is expunged from the server and
    dropped locally, counted from a `trashed_at` stamp written when it
    arrived. Mail you filed into that folder yourself carries no stamp
    and is never reaped.
  - **`D` is refused** where the move could not be pushed: a read-only
    source, or a trash folder excluded from sync. Stranding a message
    locally while the server keeps it is not deleting it. The sample
    config no longer excludes `Trash` for this reason.

  `pony folder dedup` still deletes permanently rather than moving
  thousands of redundant copies into the trash to be deleted again in a
  month; its typed-count prompt is the explicit confirmation the
  principle asks for.

### Fixed

- **An mbox folder is read in position order, not text order.** A
  `storage_key` there is a decimal position, so ascending key is
  ascending byte offset — but `list_messages` and the rescan planner
  sorted the keys as text, which puts `"10"` between `"1"` and `"2"`
  and walks a folder as a permutation of itself instead of one forward
  pass. Measured at about 4 % on an SSD, and worth more wherever a seek
  costs something; a listing that answers `"10"` before `"2"` was wrong
  either way. Each backend now orders its own keys
  (`MirrorRepository.storage_order`), because a Maildir key is a
  filename with no position to sort by.
- **"Flushing mail storage — do not interrupt…" is printed only when
  there is something to lose.** It went to stderr for any open mbox
  handle at all, so merely reading a folder and quitting announced it
  over a flush that had nothing to write. A warning that cries wolf on
  every read is one a reader learns to ignore, including in the one
  case it exists for; it now appears only when a handle holds a change
  the file does not have yet.
- **Opening an mbox folder no longer re-reads the whole file.** An mbox
  has no index of its own, so the offsets of its messages were found by
  reading it twice on the first access of every run: a pass for the
  `From ` boundaries and a scattered one over every message's header
  block for its deleted mark. On a three-gigabyte archive folder that is
  2.5 s plus 8.2 s, paid again on every start, for a table that is a
  pure function of the file's bytes. It is now cached in a sidecar
  beside the mbox and accepted only while the file's size and mtime
  still match it, so a cache that is missing, stale or corrupt costs one
  rebuild rather than a wrong answer — and a read-only mirror simply
  rescans.
- **Deleting or moving several messages in an mbox folder no longer
  rewrites the file once per message.** `mailbox.mbox` returns from a
  flush after an `fsync` when messages were only appended and copies the
  entire file when any was modified — and tombstoning the source is a
  modification. The move committed inside itself, so deleting fifty
  marked messages from a three-gigabyte folder rewrote it fifty times,
  5.6 s each: four and a half minutes for an operation that is now one
  rewrite. Deletion already deferred its flush for this reason; the move
  now does too, and the batch commits once.
- **Deduplicating a folder on an account with no IMAP side now finds the
  duplicates.** The planner skipped every row without a UID, on the
  grounds that such a row is a local-only draft the server has not seen.
  No row on a local account ever has one — mbox `stamp_uid` is a no-op
  because an mbox key is a position, and no sync visits the account to
  assign one — so the check skipped not the drafts but the entire
  folder, and the command reported no duplicates however many were
  there.
- **Permanently deleting a message on an account with no IMAP side now
  deletes it.** It marked the row `TRASHED` and left the rest to the
  next sync, for every account alike. On an account with no server there
  is no sync to expunge it and the retention sweep that would reap the
  row runs only inside one, so the message was hidden from every view
  with its bytes in the mirror for ever. The row and the mirror copy now
  both go, at once.
- **Compacting an mbox folder no longer loads the folder into memory.**
  Every surviving message was parsed into a `mailbox.mboxMessage` and
  written back out, which held the whole folder at once — 1.11 times the
  file's size, so a six-gigabyte folder asked for seven and was killed
  before it finished. Survivors are copied as byte ranges now, which is
  also the only way to guarantee that what comes out is what went in: a
  non-ASCII envelope line does not survive a parse.
- **A bounded all-day recurring event is no longer invisible.** RFC 5545
  requires a recurrence rule's `UNTIL` to carry DTSTART's value type, so
  an all-day series bounded by a date arrives as `UNTIL=20251113` — the
  shape Google Calendar gives every birthday, anniversary and holiday
  with an end. `dateutil` refuses a date-valued `UNTIL` next to the
  timezone-aware anchor the expansion builds, and the error took the
  whole series with it: no occurrence rows, so the event appeared in no
  agenda, day or grid view, with nothing to say it was there. The date
  is now read as a whole-day bound in the anchor's own zone, which keeps
  an instance falling on the `UNTIL` day itself.
- **An event the server holds as an exception to its own rule is no
  longer dropped.** When DTSTART falls on a weekday the rule's `BYDAY`
  excludes, `dateutil` generates nothing — but the server had still
  sent an override for that instant, saying the instance exists. The
  expansion consulted overrides only at instants the rule produced, so
  the one meeting in such a series vanished. An override at a
  `RECURRENCE-ID` the rule never generated is now an occurrence too,
  unless an `EXDATE` excludes it: that is the one case where master and
  override disagree on purpose, and the exclusion wins.
- **A calendar sync that pushes one event no longer re-expands every
  recurring event in the calendar.** When the CTag says the server has
  nothing new, the sync takes the fast path and only pushes what is
  waiting — but it reported the UIDs it had changed as "unknown", and
  `rebuild_caches` reads that as *every master*. So editing a single
  event made a 13,000-component calendar expand all 11,001 of its
  masters, every sync, and a calendar of 397 did the same for one
  pushed update. The three push helpers now return the UIDs they
  touched and the fast path reports them, so the rebuild is the size of
  the change. The spec already required this of every path
  (`SYNCHRONIZATION.md` §9); the fast path was the one that did not.
- **++t++ and ++ctrl+t++ no longer crash the `.eml` viewer.** The message
  panel binds both, and the panel is what `pony view` mounts, but the
  viewer read the part index with `int()` — and both keys send `'T'`.
  It also took ``0`` for "every attachment", a meaning ``0`` has nowhere
  else: it is the message as it arrived. The viewer now reads the index
  with `message_export.part_key` and opens and saves through the same
  two functions the reader uses, so one numbering covers both.
- **Saving a draft whose attachment has gone says so instead of
  returning a server error.** `send` caught `FileNotFoundError` and
  refused politely; saving the identical form let it out of the route.
- **`pony sync <local-account>` says there is no server to sync with.**
  It reported "Nothing to sync — already up to date", which claims a
  sync that cannot happen: the command skips local accounts, so the plan
  came back empty. It now names the account and points at `pony rescan`.

### Added

- **++f3++ syncs both halves at once.** ++ctrl+g++ syncs the half in
  front of you — mail in the reader, the calendar in the agenda — and
  there was no way to ask for both. ++f3++ is that key, live wherever
  you are, and it arms or restarts both cadences exactly as each half's
  own key does. A function key because no terminal without the kitty
  keyboard protocol can encode `ctrl+shift+g`: such a terminal reports
  plain ++ctrl+g++, so the binding would fire on the wrong press. In the
  browser the chrome carries a **Sync all** button beside **Sync**,
  which is how a phone reaches it.

### Changed

- **A calendar no longer stops syncing because too much of it changed.**
  Two safety halts asked for a confirmation nothing in the calendar
  could give: they were caught per calendar, turned into an error
  string, and that calendar then failed the same way on every later run
  with no `--yes` to answer. The mass-deletion halt is gone — the server
  is what a mirror mirrors, which is the reading the mail half settled
  on for the same guard, and a large removal is now applied and logged
  with a sample of hrefs from each side. The mass-push guard now holds
  only that calendar's *uploads*, so the calendar keeps pulling, which
  is the direction that cannot duplicate anything; the rows wait rather
  than going out as duplicates of resources already on the server.

### Fixed

- **A calendar whose collection URL moves is re-keyed, not deleted and
  re-added.** What is gone from the server was decided by comparing
  hrefs, and the spec's own §2 calls the href ephemeral and the UID the
  identity. So editing an account's CalDAV address, or a server
  migration, answered with a wholly new set of hrefs for the same events
  and read as the entire calendar being deleted — 100 % of it, which
  tripped the mass-deletion halt and stopped that calendar syncing for
  good. The slow path now fetches what the server has and the index does
  not *before* deciding what is gone, and compares UIDs: a resource whose
  UID is already here is re-keyed in place, keeping that row's local
  flags and trash state. A row with no href is never a candidate, since
  it is a local create waiting to be pushed.
- **A calendar account whose OAuth token cannot be refreshed no longer
  abandons the accounts after it.** `OAuthError` is a `RuntimeError`,
  not a `CalDAVError`, so a per-account loop that caught `CalDAVError`
  did not catch it. `pony calendar sync` caught it nowhere and stopped
  on the first account that failed; neither front end caught it where
  `build_auth` raises it, which is where a Google account fails first
  — a refresh token the server has revoked. The command line and the
  runner behind the terminal and the browser now share one table of
  what a per-account failure can be, and one wording for it, so one
  cannot survive what the other dies on.
- **An event created in the calendar is no longer deleted from it, or the
  calendar stuck, on the next full sync.** A `DAV:href` is a URI, so the
  same resource can be spelled with a path character either literal or
  percent-encoded. The href the push computed encoded the `@` that ends
  every UID the calendar mints, and the href a response parsed back
  decoded it — two strings for one resource, compared as strings. So
  every locally created event read as *deleted from the server*: below
  the mass-deletion threshold its row and mirror file were removed and
  re-fetched, losing that row's local flags and trash state, and at or
  above the threshold the safety halt stopped that calendar syncing for
  good, with nothing able to answer the confirmation it asked for. A
  five-event calendar with two new events reached it. Every href now
  goes through one canonicalizer, on both sides, and a row holding
  another spelling is re-written the first time a sync sees it rather
  than migrated. The guard's own note that tripping it at 100 % "is
  almost always an href-format mismatch" was describing this.
- **A component the server dropped no longer fails its whole calendar
  when its mirror file is already gone.** `MirrorRepository.delete`
  raises `ResourceNotFoundError`, which is a `MirrorError` and not an
  `OSError`, and all four callers that meant "already gone is fine"
  suppressed `FileNotFoundError` — which it never raises. The protocol
  now says what `delete` raises.
- **The automatic reset offered after a schema change no longer deletes a
  local account's archive.** When the index database predates the running
  version, Pony explains the three steps to move to the new schema and
  offers to perform the first two. Its list of what to delete was built
  on the spot — every configured account's mirror directory, handed
  straight to `rmtree` — rather than through the planner `pony reset`
  uses, so it lost all three of that planner's guards. A local account
  has no server to re-fetch from, which is why `pony reset` keeps its
  mirror; this path deleted it and then said to run `pony sync`, which
  skips local accounts entirely. A mistyped `mirror.path` naming a
  directory that holds no mirror was deleted the same way. Both ways in
  now share one planner: a local mirror is listed as kept, with the
  `pony rescan` that re-indexes it, and anything that does not look like
  a mirror Pony wrote aborts the reset before the prompt.
- **++ctrl+g++ no longer stops syncing an account for the rest of the
  session.** When every connection attempt to a host times out, the sync
  engine records that host and fails the remaining accounts on it fast,
  so one dead server cannot cost one timeout per account. The record was
  kept on the service object and never cleared, on the reasoning that one
  service is built per run — true of `pony sync`, which constructs it
  inside the command, and of the reader's ++g++ dialog, which builds one
  per press, but false of the two paths that matter here: the terminal
  builds one at startup for its periodic sync and ++ctrl+g++, and the
  browser one per server. So a single timeout — a laptop that slept, a
  VPN that dropped, a moment of bad wifi — put the host on the list and
  kept it there: every later ++ctrl+g++ skipped the account *without
  trying it*, reporting nothing to sync, while `pony sync` in another
  window worked. The record now belongs to a run, cleared when planning
  starts, which is what its own documentation always claimed.
- **Searching inside a large folder is no longer measured in minutes.**
  Narrowing a search to one folder hands SQLite an index that also
  satisfies the date ordering for free, so it drove the query from
  `messages` and asked the full-text index whether each row of the
  folder matched — one whole full-text query per message. On a
  19 000-message archive that was **71.8 s**, against 10 ms for the
  same search account-wide, where the planner happens to drive from the
  full-text side anyway. The match is now a rowid subquery, which is
  evaluated once: the same search runs in **47.7 ms cold, 11.6 ms
  warm**, and an account-wide one is unchanged. Leaving the message
  body out of the hit list, which came earlier, saved a useful 2.5× on
  the projection but could not touch this — the cost was the join
  order, not the payload.
- **Opening a large folder no longer waits on the message bodies.** The
  folder list reads a dozen narrow columns, but they are stored after
  the body in the row, so reaching them meant pulling the row — and the
  message table is 632 MB of a 1.28 GB index here. The index that
  serves the folder list now carries those columns itself, so the list
  is built from the index alone: **687 ms down to 76 ms** for a
  14 600-message folder. Existing indexes gain the new one on first
  open, which takes a few seconds once and says so.
- **The sync countdown no longer freezes at `0:00` after a sync by hand.**
  ++ctrl+g++ syncs now and arms the repeating timer from that point, and
  both front ends repaint their countdown when a run finishes by reading
  the next deadline off the scheduler. The scheduler set that deadline
  *after* telling its listeners the run was over, so what they read was
  the deadline of the run that had just finished — a moment already
  past, which a countdown renders as `0:00` and has no later reason to
  repaint. The cadence kept running throughout; only the indicator said
  otherwise, which is indistinguishable from a sync that stopped trying.
  The next deadline is now set before the listeners are told.
- **A long paste into the terminal no longer disappears in Windows
  Terminal.** A paste over 5 KiB opens Windows Terminal's large-paste
  warning, which takes focus from the terminal; Textual hears the blur
  and takes focus off every widget until the window reports focus back.
  Confirming the dialog sends the paste *before* that report, so it
  reached a screen with nothing focused and was dropped: the composer's
  body got its cursor back and stayed empty. A key press or a click
  already counted as proof the window had focus again; a paste now does
  too, so it lands in the widget that had focus before the dialog.

- **HTML pasted into a plain-text body is read as HTML where it stands.**
  Two kinds of message were unreadable, and they are opposites. An APS
  election mail arrived as a `multipart/alternative` whose plain part was
  markup from end to end — one generator filling both alternatives and
  mislabelling the first — and Pony took the header at its word and showed
  raw `<div>`s. A reply from a colleague was 95 lines of prose and quoted
  text followed by an institutional signature block pasted as markup, and
  reading *that* as HTML threw away the line structure: 235 newlines and 75
  `>` quote markers collapsed into one paragraph.

  No single verdict per message can be right about both, because the second
  message is genuinely both. So the decision is made per island of markup
  rather than per message: only the markup is handed to the HTML stripper,
  and every byte outside it is passed through untouched, which is what
  keeps the paragraphs, the quoting and the sender's own alignment. A part
  that is markup throughout simply forms one island and is read entire.

  Markup is told from prose that merely *names* tags by whether the tags
  are used — a closing tag that matches an opener, a stray closer, an
  attribute, or a comment — and not by counting them, because
  `Use the <table> element, not <div> soup.` carries as many tags as
  `<span>Madrid</span>`. The scanner knows tag names, so
  `<comunicacion@iqf.csic.es>`, `a < b` and `<https://example.test>` are
  text. When the test is wrong it can only spoil the few characters it was
  judging, never the message around them.

- **A reply quotes with HTML, not with `>` characters inside HTML.** The
  text half of a reply marks each quoted level with `>`, which is how
  plain text has always done it. The HTML half escaped that same text,
  markers and all, into a single `blockquote`: the reader saw a quote
  bar with a column of `>` inside it, and — because the markers were
  content and not structure — the next client in the thread reflowed
  them into the middle of the lines when it quoted back. Two hops in and
  everything older than the newest message arrived as a wall of
  `> ... > ... >`. The HTML half now nests one `blockquote` per level,
  the way every other client does, and keeps the original's own line
  breaks and indentation, so a quoted table or a quoted snippet of code
  survives.
- **A quote written in HTML now reads as a quote in the terminal.** The
  reader knew nothing about `blockquote`, so an HTML-only message
  arrived with its quoted levels flattened into the surrounding text,
  with nothing to tell the sender's words from the ones they were
  answering. Each level is now `>` per level, as the text half of the
  same message would have been, and `<pre>` or `white-space: pre`
  content keeps its line breaks and spacing instead of being collapsed
  into one line. A reply quotes what the reader shows, so this is also
  what a reply to an HTML-only message now carries.
- **A search no longer reads every hit's message body**: `search`
  selects every column and one of them is the whole body, so a hit list
  — which shows the correspondent, the subject and the date — pulled
  *limit* bodies out of SQLite and decoded them to drop them. The cost
  is set by the size of the mail rather than by how well the query
  narrows: measured on 500 hits, the body was 30 % of the search at
  1.2 KB a message and 85 % at 40 KB, the same either way whether the
  term matched three messages or three thousand. A folder of large
  archived mail is where that lands, which is why searching one felt
  slower than searching anywhere else. Both front ends and `pony
  search` now go through `search_message_summaries`, the projection the
  folder list already had.

- **A link's own words answer a click**: a message reading
  `Please <a href="mailto:ada@example.test">Contact Ada</a>` drew the
  anchor's words as ordinary text and a two-cell ✉ token after them, and
  only the token was clickable. The words are the whole of what looks
  like a link, so a mouse aimed at them — which is where a mouse goes —
  did nothing at all. They are now inside the clickable region, for
  addresses and web links alike.

- **An address asks before it opens a composer**: clicking one used to
  replace the message being read, with no sight of the address and no
  way back to where you were. Both kinds of link now open a dialog
  naming the target first — ++o++ opens a web link, ++c++ composes to an
  address, ++y++ copies, ++escape++ does neither. The words an anchor
  shows and the place it goes are chosen separately by the sender, so
  `<a href="mailto:billing@elsewhere.test">accounts@yourbank.test</a>`
  reads as one address and would write to another; the dialog is where
  that is visible. Copy moves from ++c++ to ++y++ to make room, matching
  the reader's own ++Y++.

- **A URL printed inside a link's text no longer splits the link**:
  `<a href="https://track.test/x">Visit https://real.test</a>` had the
  printed URL linkified in place, which opened a second link inside the
  first and cut the anchor's words in half in the reader and in the
  plain-text body. One anchor is one link, and where it goes is its
  target, not the address the sender chose to print.

- **The browser shows a link's words rather than repeating its target**:
  the same anchor came out as `Contact Ada ada@example.test`, because the
  page drew the words as text and then the link as its own target. The
  address a `mailto:` link would write to is now its `title`, since its
  `href` is a `/compose` URL and the address would otherwise be nowhere
  on the page.

- **An event opened to be read can be deleted from there** (++shift+d++):
  the detail dialog — what clicking an event, or ++enter++ on its row, puts
  in front of you — offered only Back and Edit, so deciding to drop an event
  meant closing it and finding the row again. It takes the same key the views
  use, and asks the same confirmation.

- **The event form's Delete is reachable at last**: it was ++ctrl+d++, which
  Textual's text input binds to delete-character and resolves before the form
  does, so the key edited the field it was typed in and the footer could not
  list it at all; in the browser, where the same table drives the event page,
  ++ctrl+d++ opens the bookmark dialog. It is now ++f8++, which no field and
  no browser claims, and a test presses it with a field focused rather than
  calling the action behind it.

- **Printing says it started, and stops waiting on a converter that
  hangs**: the PDF converter is an external program, and nothing was
  said between the folder being chosen and it finishing — seconds on a
  cold start. `subprocess.run` was also given no deadline, so a
  converter that never returns (LibreOffice blocking on a profile lock
  left by a crashed instance is the usual one) left the worker waiting
  with nothing on screen and nothing logged: choosing a folder looked
  like it had done nothing, for ever. The dispatch is announced, the
  converter gets 120 seconds, and a timeout is reported like any other
  failure.

- **A sandboxed mirror stays where the config puts it**: `mirror.path`
  was resolved before being confined to `PONY_ROOT`, and containment
  compares spellings. A symlink above the root — the system temporary
  directory on macOS is one, `/var` being a link to `/private/var` —
  gave the resolved path a prefix the root did not share, so a mirror
  already inside the sandbox was relocated into it a second time under
  a `%2F` component. Reads found nothing there, a rescan indexed
  nothing, and `reset` deleted the wrong tree.

- **The index migration says it is happening, and how far along it is**:
  opening a v3 index on 2.0.0 rewrites every message row and reindexes
  every body first, which is minutes on a large mailbox — and it printed
  nothing, because `pony sync` says nothing until planning starts. A
  one-time reindex was indistinguishable from a hung sync, so it got
  interrupted, which starts it over. It now names both schema versions
  and the message count up front, counts the table rewrite and the
  search-index rebuild on one overwritten line, and reports how long it
  took. Every command opens the index through one helper, so this is not
  `sync` alone; a front end that reports nothing of its own logs the two
  milestones instead.

- **A sync failure says what failed**: both front ends built the message
  from `str(exc)`, and the failures a sync meets have nothing to say —
  `TimeoutError()`, a bare `OSError`, a dropped TLS connection all
  stringify to `""`. The browser showed `Sync failed: ` and stopped; the
  reader's `str(err) if err else "unknown error"` never reached its
  fallback, an exception being truthy however empty. A reason with no
  text now falls back to the exception's class, and the browser logs the
  traceback.

- **A new event starts on its summary**: the terminal's event form opened
  on the calendar dropdown, because that is its first focusable widget —
  so the first thing typed went nowhere, and an arrow key reached for the
  next field changed which calendar the event would land in instead. It
  opens on the summary now, for an edit as well as a new event, which is
  where the browser's form already put the cursor.

- **An event deleted on the server is deleted here**: a calendar's
  incremental sync (`sync-collection`, RFC 6578) read a removed resource
  only from a `propstat` status, and a removed resource has no properties
  left to report on — Google, Sabre/DAV and Radicale all say it with a
  `status` on the `response` itself. The deletion was read as a change,
  fetched, answered with nothing, and the local copy stayed in the index
  and in the agenda. Nothing re-checks the server's full membership once a
  sync-token is stored, so it stayed for ever. `410 Gone` counts as removed
  beside `404`, and a status line with no reason phrase is read the same
  way. A calendar already carrying such a row is cleaned up by one
  `pony calendar sync --force`, which drops the stored token and compares
  the whole collection again.

- **One command line, and the calendar has no application of its own**: the
  calendar's commands are declared in Pony's parser, so `pony --help` lists
  both halves and `pony calendar --help` lists the calendar's — where
  before, everything after `calendar` was handed to a second parser that
  printed another program's help and could disagree about what a flag
  meant. `pony calendar tui` and `python -m chronos` are gone with the
  second application they launched: the agenda is a screen of the one app,
  on ++f2++. `pony calendar invite.ics` still works and now means
  `pony calendar import invite.ics`.

  Running a calendar command with no `[calendar]` table also answers
  better: it says what to add and where, and offers to add it to the
  configuration you are on, where it used to try to write a
  calendar-shaped file over it and refuse because that file exists.

- **The calendar is told where its files are instead of looking it up**: a
  `CalendarPaths` now travels as an argument — on the runtime, the CLI
  context, the TUI's services and the credentials provider — where a
  module global set by `chronos.paths.activate()` used to answer for
  twenty call sites across eleven modules. One consequence is visible in
  a configuration file: an account's `mirror_path` is kept as declared and
  resolved against the root the calendar is actually running under, so
  `pony calendar account add` no longer writes the resolved default into
  the file (which pinned the account to that run's data directory), and
  moving a data directory moves the mirrors with it. Files that already
  carry an explicit `mirror_path` are unaffected.

- **The message list reads its folder off the event loop**: the SQL that
  finds a folder's rows ran on the terminal's event loop with no limit on
  it, so opening a large folder froze the interface for as long as SQLite
  took — only the row *insertion* was in a worker. The query is in the
  worker now, and so is search, which is the slowest read the reader can
  ask for. While a load is in flight the list says so in its border, has
  nothing selected and nothing to act on; a key pressed in that moment is
  told the list is still loading instead of quietly doing nothing, and the
  reader pane follows the cursor once the rows land. A read that fails says
  so and leaves the list usable, rather than waiting for rows that are not
  coming.

- **The file pickers survive what a real home directory holds**: a symlink
  into a network share that is down makes `Path.is_dir()` *raise* rather
  than answer, and Textual calls it while sorting a directory's listing —
  so the save-folder picker and the attachment picker crashed as they
  opened, for as long as the mount stayed down, with no way to save a
  message or attach a file. An entry that cannot be looked at is left out
  of the listing instead. The save picker also opens at the downloads
  directory when nothing else is remembered, rather than at the top of
  your home.

- **`PONY_ROOT` relocates the downloads directory too**: the fallback
  reached for `~/Downloads` through the home directory, which went around
  the guarantee that a sandboxed run resolves every directory underneath
  the root — so the test suite wrote into the real one, and the
  save-folder picker browsed it.

- **One request repaints the browser's page after an action**: the list and
  the unread counts beside the folders were two fetches, the second not
  starting until the first had landed — two round trips on every archive
  and every mark-as-read, and a window in which the list had been
  repainted from after the action while the counts still said what they
  had said before it. The counts are a projection of those same rows, so
  `/mail/panes` answers with both and the page swaps each half into place.

- **`S` in the browser takes the selection it offers**: the prompt invited
  `0`, `T`, `1,3`, `1-3` or `*`, then sent whatever was typed to the part
  route as a single part name — so anything but one bare number was
  answered with a bare "Which part?" page that replaced the application.
  The grammar now lives in `pony.message_export` where both front ends
  reach it, the answer comes back as the parts it names, and each one
  downloads with the page left where it was. A message with no part of
  that name says so in a notice instead of a navigation.

- **The browser says a sync is running, and what it is doing**: the
  engine reports its progress through a callback — connecting, scanning
  a folder, so many operations of so many — and the terminal has drawn
  every one of those into its sync dialog all along. The browser threw
  them away and showed a notice saying "Syncing…", which expired after
  eight seconds while the sync ran for minutes: from then on the page
  looked idle, and pressing the key again only got "Sync already
  running." The server now keeps what the engine last said and serves it
  at `/sync/status`; the chrome carries that sentence, with a bar where
  there is a count to draw one from, for as long as a sync is running —
  including the periodic thread's, which is the run that refuses `g`,
  and after which the list is redrawn because what it fetched was not on
  screen yet.

- **The browser's message list keeps its place**: which row the cursor is
  on is the page's own state and no URL carried it, so closing a message
  with `q` and leaving the composer both came back to the *top* of the
  folder, however far down it the reader had been — and a new message,
  which names no message to come back to, landed on the default folder.
  A folder URL now names the row (`id`, as on `/message`, where the same
  parameter opens one), and the composer carries where it was opened
  from, so Discard, Send and Save draft all return to it.
- **The F1 cheatsheet lists every key again**: the panel was hand-maintained
  against a comment asking for it to be kept in sync, and had fallen behind —
  ++shift+g++ (goto folder), ++e++ (edit draft), ++s++ (save), ++ctrl+p++
  (print), ++shift+o++ / ++shift+s++ (every attachment), ++ctrl+g++
  (background sync), ++less++ / ++greater++ (first / last row) and
  ++space++ / ++page-down++ (paging) were all bound and none of them were
  listed. Each row now carries the binding keys it documents and a test
  compares those against the keys the app, the reader and its panels declare,
  in both directions, so neither a missing row nor a stale one survives.
  `docs/tui.md` gained the same keys.

- **A message whose local copy is missing says what to do about it**: when an
  index row pointed at a mirror file that was no longer on disk, the reader
  showed the raw `KeyError` the mirror raises and wrote a fresh traceback to
  the log on every keypress, since the row re-renders whenever the cursor
  lands on it. It now names the condition `pony doctor` already reports and
  points at `pony rescan`, which reconciles it, and logs it once without a
  traceback.

- **Archiving no longer uploads a second copy on servers without UIDPLUS**:
  a message archived with ++a++ is moved locally at once and pushed with
  `UID MOVE` on the next sync. When the server confirms the move but reports
  no COPYUID — Courier-derived stacks do not — the row kept no UID, which made
  it indistinguishable from a composed draft that had never been uploaded, so
  the following sync `APPEND`ed it to the archive folder as well. Every
  archived message ended up twice on the server, and the orphaned copy came
  back as a duplicate row on the next pass. Such rows are now stamped as
  server-confirmed and wait to be adopted by `Message-ID` instead of being
  re-uploaded; the same applies to an `APPEND` the server accepts without
  returning APPENDUID.

- **The composer's Alt shortcuts work again on terminals that report key
  text**: Textual 8.2.7 began asking terminals for kitty's "report associated
  text" enhancement and then discarded the alt modifier from any key event
  carrying text. Windows Terminal duly answered Alt+A with
  `CSI 97;3;97u` — the modifier *and* the letter — so the composer saw a bare
  `a`, typed it into the message and never opened the attachment picker;
  ++alt+e++ and ++alt+m++ went the same way. Textual is pinned below 8.2.7
  until that is resolved upstream, and the key encodings are now tested
  against raw terminal bytes, which is the only layer where this is visible —
  `Pilot` injects key names and cannot see it.

- **Holding shift no longer types the letter**: with Caps Lock on, or shift
  held because the footer spells the shortcut "Alt+A", a terminal sends
  `ESC A`, which is the distinct key `alt+shift+a`. Unbound, it fell through
  to the focused field and inserted a capital letter into the message. Every
  composer shortcut now answers to both forms.

- **A pasted address list keeps every line**: Textual's input pastes only the
  first line of the clipboard, so a list copied one address per line out of
  another mail client silently lost every recipient after the first. Newlines
  are now treated as the separator they are.

- **`pony sync` no longer stalls on a two-sided flag change**: when a message's
  flags had changed both locally and on the server, the merge issued its `STORE`
  from the main thread while the background fetch thread was still inside a
  `FETCH` on the same connection. imaplib is not thread-safe, so the two
  commands interleaved their tags and each thread blocked on a completion the
  other had consumed — a sync that hung with no output and no error. Flag merges
  now run with every other server mutation, after the fetch thread is joined.
- **A crashed fetch thread ends its folder instead of hanging the sync**: the
  consumer waited on an untimed queue, so a producer that died before posting
  its sentinel wedged the process permanently. It now notices the thread is
  gone, reports the folder as failed, and leaves the sync watermark unadvanced
  so the next run retries those messages.

- **Clicking a recipient suggestion picks that address**: the completion list
  under a To/Cc/Bcc field drew a border the moment it took focus, which pushed
  every row down by one. A click therefore landed on the neighbour of the
  address aimed at, or on the new border and selected nothing at all. The list
  now keeps identical geometry focused and blurred.

### Added

- **The browser front end has Pony's own mark on the tab**: the horse of
  the desktop icon, white on the red it is drawn in, served as an SVG
  for anything that can scale one, a 32-pixel PNG for anything that
  cannot, and a 180-pixel square for the iOS home screen. The outlines
  of the mark are too thin to survive a sixteen-pixel tab, so the badge
  is filled: what is left to recognise at that size is the colour. The
  same red is offered as the `theme-color`, which a phone paints its own
  bar with while the page is open.

- **Attachments open in the viewer you configure**: a new `[viewers]` table
  maps a MIME type to the program that opens it, so `"application/pdf" =
  ["zathura"]` sends a document straight to the reader you want instead of
  wherever the desktop happens to point. Calendar types need no entry: ++i++
  on a message carrying an `.ics` reads it in place. Each value is an argv list
  rather than a shell command line, so nothing about quoting differs between
  platforms, and the attachment path is appended as the final argument. Types
  not listed still go to the OS default handler, which is what every
  attachment did before. Because the association lives in `config.toml`, it
  travels between machines with the rest of the configuration rather than
  having to be re-registered in each desktop's MIME database. The table also
  applies to the standalone `pony view` viewer.

- **Sent folders list recipients, not senders**: the message list's From column
  becomes a To column in a Sent folder, where the sender is the user on every
  row and only the recipient tells the messages apart. The folder is recognised
  from the account's `sent_folder` setting when it is configured, and otherwise
  by name — `Sent`, `Enviados`, `Envoyés`, `Gesendet` and the other localised
  names servers use, matched without regard to case or accents. Search results
  span folders and keep showing the sender.

- **A countdown to the next scheduled sync**: when periodic background sync is
  armed — by `background_sync_enabled` at startup, or by `ctrl+g`, which arms
  repeats — the folder panel's border title carries a clock and the time
  remaining (`Folders ◷ 9:30`), to the nearest 30 seconds. Previously nothing
  distinguished "syncing is scheduled and quiet" from "syncing is not
  configured at all". A sync in
  flight still takes the title over with its spinner; the countdown returns
  when it finishes.

### Fixed

- **`q` in search results closes the open message first**: with a search hit
  open in the reader and the message list focused, `q` or `escape` left
  search and reloaded the folder but kept the reader open, so the reader
  could only be closed by leaving search. The first press now closes the
  reader and keeps the results; a second press leaves search.

- **Sync no longer marks incoming mail as read**: bodies were downloaded with
  `FETCH RFC822`, which RFC 3501 §6.4.5 defines as `BODY[]` — a non-peeking
  body fetch, so the server set `\Seen` as a side effect of the download. The
  message still looked unread on that pass; the next sync read the flag back
  and stamped it locally, and on every other client of the account. The fetch
  now uses `BODY.PEEK[]`. Messages already marked read this way cannot be
  recovered — their prior flags were never recorded — so restore them with
  `u` (mark unread) in the reader.

- **Sync no longer stalls when the network drops packets**: IMAP connections
  were opened without an explicit timeout, so a silently dropped SYN cost the
  kernel's full retry ceiling — about 130 s per attempt on Linux — rather than
  failing. Setting the timeout was not enough on its own: imapclient 3.1.0
  accepts a connect timeout for TLS connections and then discards it, so
  `imap_client` now subclasses its TLS transport to apply the value. A timed
  out connect is retried on a fresh source port, which matters when a network
  spreads flows over several paths and one of them is dropping; only once the
  attempts are exhausted are the remaining accounts on that host skipped for
  the run. New setting: `imap_connect_timeout_seconds` (default 10).

- **Sending no longer freezes the app**: `smtp_sender` called `smtplib`
  without a timeout, so an unreachable server blocked for the same ~130 s, and
  the connect ran inline on Textual's message pump — freezing the whole
  interface rather than just the send. The connect is now bounded by
  `smtp_connect_timeout_seconds` (default 10) and retried on a fresh source
  port, and the SMTP conversation runs in a worker. Only the connect is
  retried: past `DATA` a retry risks delivering the message twice. Failures
  now name the host and repeat what the server said, so a rejected recipient
  reads differently from an unreachable server, and connect retries are
  reported as they happen. A STARTTLS refusal previously escaped as a raw
  `smtplib` exception past the composer's error handling.

## [1.0.0] - 2026-07-30

First stable release. Pony Express is a terminal-first mail client: IMAP sync
into a Maildir or mbox mirror, a SQLite index over it, a three-pane Textual
reader, and SMTP out. Local accounts read and send from a tree that already
exists on disk, without any server.

**Pony owns the mirror.** It writes flags, moves and deletions into the tree,
so nothing else may write to the same files while it is running. Bring mail
another tool manages in with `pony folder mirror` rather than pointing both at
one directory. Two Pony instances on one account are fine.

The 1.0 line commits to the on-disk shapes — the `config.toml` schema
(version 2), the mirror layout, and the SQLite index — and changes to them
from here will come with a migration rather than a rebuild. This release is
where the mbox layout settles: see the upgrade note below.

**Not in 1.0**, so you know before you install: authentication is password-based
(`plaintext`, `env`, `command` or `encrypted` credential backends) — there is no
OAuth, which Gmail and Outlook now require for IMAP, so those accounts need an
app password. There is no POP support. mbox mirrors rewrite the whole file when
they commit, so a hard kill can still cost the most recent writes; prefer
Maildir where durability matters.

### Upgrading

**mbox mirrors keep deleted messages until they are compacted.** A storage key
in an mbox is the message's position, so removing a message renumbered every
message after it and left the index pointing at the wrong mail. Deleting now
marks the message and leaves it in place; it disappears from Pony immediately,
but the bytes stay in the file until compaction reclaims them, which happens
with trash retention on the next sync. Expect an mbox folder to grow slightly
between syncs, and expect the first sync after upgrading to renumber it once.
Maildir mirrors are unaffected.

### Added

- **Background synchronization.** `Ctrl-G` starts a sync that does not block
  the reader: it auto-confirms every folder, still honours the mass-deletion
  guard, and shows a spinner on the folder pane's border title as its only
  visual footprint. It can also run on a timer — `background_sync_enabled`
  and `background_sync_interval_seconds` (default off, 600s). Starting a
  foreground sync while one is running, or vice versa, is refused rather than
  overlapping two IMAP sessions on one account.

- **New-mail indicator.** An icon appears against any account whose INBOX has
  unread mail, and in the terminal window title, so a minimised Pony still
  tells you something arrived.

- **Print a message to PDF**: press `Ctrl-P` in the message view (or the standalone
  `.eml` viewer) to render the current email to a PDF in a folder you pick.
  Pony reuses the same self-contained HTML as the browser view (`w`) and shells
  out to whichever HTML-to-PDF converter is installed — Chromium/Chrome,
  `wkhtmltopdf`, WeasyPrint, or LibreOffice — so no new dependency is bundled.
  A guidance notification is shown when none is found.

- **Resizable panes**: `Ctrl-←` / `Ctrl-→` move the boundary between the folder
  list and the rest of the window, and `Ctrl-↑` / `Ctrl-↓` move the one between
  the message list and the reader. The same boundaries can be dragged with the
  mouse — the handle is the border each pane already draws, so no screen space
  is given up to it. Sizes are saved to `ui_state.json` in the data directory
  and restored on the next launch.

### Security

- **`pony message attachment` could write outside the working directory.**
  With no `-o`, the destination was the working directory joined with the
  filename from the message's `Content-Disposition` header — a value chosen
  by the sender. A crafted `filename="../../.bashrc"` escaped the directory
  the user was in. Only the final path component is used now. The TUI save
  paths were already guarded; this was the CLI equivalent, missed when the
  0.7.0 traversal fix landed.

### Fixed

- **`pony some-message.eml` opens the viewer.** The shortcut had never once
  worked: argparse rejects an unrecognised subcommand while parsing, so the
  check that looked for a leftover filename was never reached and every such
  invocation exited with `invalid choice`. A leading argument that names an
  existing file is now routed through `pony view`. A file whose name happens
  to match a subcommand does not hijack it, and a path that does not exist
  still reports itself rather than being silently swallowed.

- **The `env` credential backend works for hyphenated account names.** The
  variable name replaced spaces but nothing else, so an account named
  `work-email` mapped to `PONY_PASSWORD_WORK-EMAIL` — which no POSIX shell
  can export, making the backend unusable for that account. Every character
  that cannot appear in a shell variable name now becomes an underscore.

- **The message list keeps its place.** Trashing, archiving or moving a
  message sent the cursor to the top of the folder instead of leaving it on
  whichever message took the removed one's slot — so deleting a run of
  messages meant scrolling back down each time. The restore ran while the
  replacement rows were still being streamed in by a worker, so it always
  found an empty table and did nothing. The cursor also now follows its
  message across a sync rather than tracking a row number, which matters
  because a background sync can land at any moment and new mail arrives
  above what you are reading.

- **Forwarded messages arrive readable.** Two defects compounded. The
  forwarded `.eml` was attached as raw bytes, so it was base64-encoded —
  RFC 2046 §5.2.1 allows only 7bit/8bit/binary for `message/*`, and a
  compliant reader descends into the part without decoding it, showing an
  unopenable blob. Separately, the forwarded body kept the CRLF line endings
  it had on the wire, which the composer's editor then adopted for the whole
  buffer; both of the composer's body splits are LF-anchored, so they failed
  silently and the entire message went through the Markdown renderer,
  collapsing the quoted text into paragraphs.

- **Contact autocomplete offers the best match first.** Both the
  frequency-ranked search and the alphabetical listing loaded their rows with
  `WHERE id IN (…)`, which returns them in rowid order — so whichever contact
  was created first won, and the least-used match was offered ahead of the
  one you write to daily. Suggestions can also be selected properly now.

- **The terminal is left as it was found.** Opening an attachment or a
  message in an external viewer could return to a terminal with its title and
  modes still altered.

- **`Ctrl-G` re-arms its repeat timer.** The periodic background sync stopped
  rescheduling after a manual trigger.

- **Attachment selection in the picker.** Choosing an attachment by number
  was unreliable for entries the list had scrolled past.

- **mbox files are closed before exit,** and the CLI's summary commands close
  their database connections rather than relying on interpreter shutdown.

- **The TUI keybindings in the documentation match the program.** Four keys
  were documented wrongly — reply-all was listed as "mark as read", the flag
  toggle as `F` rather than `!`, and trash as `d` rather than `D` — and
  mark-all-read, copy, move, edit-draft and the row-marking keys were absent
  entirely.

- **A contact whose name contains an address keeps its name.** The check that
  discards a display name which *is* an address (`"a@b.com" <a@b.com>`) tested
  for an `@` anywhere, so `Bob (bob@corp.com) Jones` was stored nameless.

- **A malformed recipient header no longer creates a contact.** A `To:` line
  reading `not an address at all` yields the bare word `not`, which went
  straight into the address book and into compose autocompletion.

- **Contacts are listed without regard to case.** Byte ordering put every
  lowercase surname after every uppercase one, so `adams` sorted after
  `Zephyr`.

- **A BBDB record with no email address stops duplicating on every import.**
  The only dedup key was the address, so a phone-only entry was created afresh
  each time — and the importer used to re-run on its own.

- **A UIDVALIDITY change no longer deletes your mail.** When a server resets
  UIDVALIDITY — a restore from backup, a migration — Pony deleted every active
  row for that folder *and its mirror files*, so anything the server no longer
  had was gone locally too. The identical server-side event triggers a
  mass-deletion confirmation when UIDVALIDITY is unchanged; the reset path
  bypassed it. A reset now discards only the stale UIDs. The server re-reports
  the same messages under the new epoch and each row adopts its new UID, so
  nothing is re-downloaded, re-uploaded or duplicated.

  Three consequences of the old behaviour go with it: a message archived
  locally was uploaded to the target while the original stayed put, leaving it
  in both folders on the server with no later sync removing either; a message
  the user had deleted came back as a second, active row while the deletion was
  stranded with no server handle; and flag changes made since the last sync were
  discarded rather than re-applied.

- **Deleted mbox messages are reclaimed.** Deleting only marks a message,
  because removing it renumbers the keys of everything after it — so something
  has to reclaim the space. Retention now does: it is already the point where
  mail stops being kept. The mirror reports how the surviving keys moved and
  the index is updated in the same transaction.

- **A message with a non-ASCII envelope line can be filed again.** Reading one
  worked, but every write failed, so a message another client had delivered
  could be opened and then neither archived, moved nor marked read.

- **Merging contacts asks first.** It is irreversible and, unlike deleting, was
  doing it without confirmation. The dialog names the record that survives,
  which the marks alone do not convey.

- **A search on a large mailbox no longer freezes the interface.** Results were
  unbounded and built on the event loop — 385 ms for a broad term over 40 000
  messages, and linear beyond that. Capped at 500, as the contact search
  already was.

- **`case:yes` is gone from the query language.** It was parsed, stored and
  then ignored: FTS5's tokenizer folds case and diacritics unconditionally, so
  there was nothing for it to switch. It read as a supported option that did
  nothing.

- **Two Pony instances can share an mbox account without losing mail.** An
  open mailbox caches its table of contents, so an instance that had been idle
  held a picture of the file from before the other one delivered into it — and
  the next flush rewrote the file from that picture, silently dropping the
  other's messages. Every mutation now takes the mailbox lock other mbox
  readers honour, and re-reads the file if it changed while the handle was
  idle. Locking alone would not have been enough: the stale view is still
  stale once the lock is granted. Maildir was never affected.

- **Deleting from an mbox no longer makes the index point at the wrong
  messages.** A storage key there is the message's ordinal position, and
  removing a message renumbered every message after it — silently, on the next
  open, long after those numbers were recorded. Four messages into a folder,
  three of the four surviving keys named a different message than the index
  believed. Deletion now marks the message and leaves it in place, so the file
  only ever grows and the numbering never moves; appends and flag changes never
  moved it either. Space is reclaimed by an explicit compaction, which is the
  one operation that renumbers and which reports where every surviving key
  moved so the index can be updated with it.

- **Opening a message in an mbox folder shows the right message.** The reader
  passes a Message-ID so the mirror can skip a full scan, and the shortcut ran
  a bare substring search and returned the first hit. It matched a longer
  Message-ID that merely started the same way, matched the copy quoted inside
  a forwarded message, and picked the first of two messages sharing an ID —
  which is ordinary for resends and list copies. It ran only when the folder
  handle was closed, so the same keystroke could show different messages
  depending on what had been opened earlier in the session. The match is now
  anchored, confined to the message's own headers, and used only when it is
  unambiguous.

- **Merging contacts no longer deletes the details you typed.** The merge kept
  only emails, aliases and message counts, discarding the source's name,
  organisation, notes, affix and last-seen date. The browser merges into the
  lowest row id — the oldest record, which is usually the stub harvested from
  a message rather than the one edited by hand — so tidying up duplicates
  destroyed exactly the information worth keeping. Merging is now field-level
  and loses nothing: blanks are filled from the other record, notes are
  combined, counts add up, and a name that cannot keep the primary slot is
  recorded as an AKA — BBDB's `aka` field, which Pony already exports — so
  merging "Alice Smith" with "Alice Johnson" keeps both. Merging a contact into itself is a no-op instead of
  deleting it, and a source that has since been deleted is skipped instead of
  raising.

- **An email address that belongs to another contact is reported, not
  swallowed.** Saving a contact with an address held by someone else silently
  dropped it, and replacing the contact's only address that way left it with
  none — reporting success both times. The save is now refused with a message
  naming the other contact.

- **Deleting a contact removes its addresses and aliases.** The foreign-key
  pragma was set inside the delete, where an open transaction makes SQLite
  ignore it, so the rows survived their contact and the address could never be
  used again. It is set when the connection is opened.

- **BBDB is now import/export only.** Pony used to import from `bbdb_path`
  and rewrite an export on every launch and every sync, so contacts appeared
  and files changed as a side effect of reading mail. Nothing happens now
  unless you run `pony contacts import` or `pony contacts export`. The
  contacts database is the single store; `bbdb_path` names the file import
  reads when given no path, and is never written to.

- **`pony contacts export` no longer overwrites your Emacs BBDB file.** With
  no path it defaulted to `bbdb_path` — the user's own file — and rewrote it
  without phone numbers, postal addresses, xfields beyond `notes`, or the
  stable record id, none of which Pony stores. It writes
  `<data_dir>/contacts.bbdb`, which is what the documentation always said.

- **A line break in a contact field no longer deletes the contact.** Records
  were written on one line and read back by requiring each line to start with
  `[` and end with `]`, so any newline split the record in two and both halves
  were silently discarded. Pony produced such fields itself — the import merge
  joins notes with newlines — which meant a contact could disappear from every
  later export, including the backup written just before a schema reset, when
  it is the only copy. Line breaks are escaped on write, and records spanning
  several lines (as Emacs writes them) are read correctly.

- **A non-UTF-8 BBDB file reports itself** instead of raising
  `UnicodeDecodeError` out of the command.

- **Searching for two words works.** Every term after the first was treated
  as part of one adjacent phrase confined to a single column, so `invoice
  paid` found nothing even when both words were plainly there, and a subject
  word combined with a body word never matched. Terms are now combined with
  AND and each may match any searched field. Repeated field prefixes
  (`subject:quarterly subject:report`) narrow instead of failing.

- **Trashed messages no longer appear in search results.** They stay in the
  index until retention reaps them, so the duplicates `pony folder dedup` had
  just hidden came straight back on the next search.

- **Search works again after upgrading from a 0.6-era index.** The v2→v3
  migration dropped the full-text index and copied the rows across before the
  triggers that populate it existed, so nothing was ever indexed: search
  silently returned nothing, for everything, permanently — an ordinary sync
  never repairs it because unchanged rows are not rewritten. The migration now
  rebuilds the index.

- **An apostrophe no longer breaks a search.** The tokenizer used shell rules,
  where `'` opens a quote — so `o'brien` made the whole query fall back to a
  path with no quote handling, pushing stray `"` characters into the search
  term where they matched nothing. Backslashes were being eaten as escapes,
  so searching for a Windows path searched for something else.

- **An mbox deletion is committed before control returns.** A deletion is
  only applied to the file when the mailbox is flushed, so a cross-account
  move, a draft cleanup or the composer dropping its pre-send draft left the
  message still in the file, to reappear on the next read.

- **Replies now thread.** Pony sent no `In-Reply-To` or `References` header,
  so every reply arrived in the recipient's client as the start of a new
  conversation rather than as part of the one it was answering. Replies and
  reply-alls now chain onto the parent's `References`, unfolding the header
  when it arrives split across lines and keeping the thread root when a long
  chain has to be trimmed. Saving a reply as a draft and resuming it later
  keeps the thread. Forwards deliberately start their own thread.

- **Accounts that do not store their password in `config.toml` can send
  again.** The composer read the literal `password` field instead of asking
  the credentials provider, so any account using the `env`, `command` or
  `encrypted` backend was offered in the From dropdown and then refused at
  send time, asking for a password it was configured never to store. Sending
  now resolves credentials the same way syncing does.

- **Local accounts with an `[smtp]` block could not resolve a password at
  all.** Every credentials backend filtered for IMAP accounts, so a local
  account configured to send fell through to the plaintext backend
  regardless of the backend it named, and reported a missing `password`
  field.

- **Forwarding no longer leaves a copy of the message in the temp
  directory.** Each forward wrote the original to a permanent temporary file
  that was never removed, whether or not the forward was sent. The copy now
  lives in a private directory the composer deletes when it closes, and is
  named after the message's subject rather than arriving at the recipient as
  `forwarded-message-dn1nwh3p.eml`.

- **Harvested contacts no longer depend on where they were harvested from.**
  Names were split into first/last by three separate implementations that
  disagreed for any name of three or more words, so the same correspondent
  became a different contact record depending on whether they arrived via
  sync, via the composer after a send, or via the reader's harvest action.
  Compound family names ("Juan José García Ripoll" → "Juan José" /
  "García Ripoll") are now handled the same way everywhere, and an address
  echoed as its own display name is discarded on every path rather than only
  during sync.

- **`pony folder mirror` keeps read and flagged state.** It re-projected each
  message instead of copying the indexed row, and a fresh projection starts
  with empty flag sets — so mirroring a folder marked everything in the copy
  unread. The TUI's copy action already preserved them.

- **Creating a folder the sync would never push is now refused.** The planner
  only issues `CREATE` for folder names that pass the account's sync policy, so
  a folder made under an `exclude` pattern stayed local forever and anything
  moved into it was stranded — with nothing said at any point.

- **The browser view and the PDF export now show the same message as the reader.**
  They decided what counted as an attachment with their own rule, so an inline
  part carrying a filename was renamed, silently dropped from the list, or —
  when it was HTML — rendered *as the message body*, meaning `w` and `Ctrl-P`
  could show different text than the pane they were opened from.

- **Every message action now acts on the highlighted message.** `w`, `O`, `S`
  and the number keys read their bytes from the reader pane — the message last
  opened with Enter — while `s` and `ctrl+p` used the highlighted row. With the
  reader on one message and the cursor on another they operated on different
  mail without saying so.

- **Local accounts work with the read commands again.** `message
  body/get/attachment/mime` and `folder list` resolved the account with an
  IMAP-only filter, so a configured mbox or Maildir account reported
  "No account named 'x' in config." — while `folder mirror`, `folder dedup`,
  the TUI and the MCP tools handled the same account fine.

- **Trashing from the reader now records when it happened.** `trashed_at`
  was left unset, so a trashed message with no server UID was dropped by the
  next sync instead of being kept for the retention period, and retention
  could not see it either. `pony folder dedup` always recorded it.

- **A Message-ID can be given with or without its angle brackets everywhere.**
  The CLI accepted both; the MCP server accepted only the bracketed form and
  silently found nothing otherwise. The lookup itself normalises now.

- **`pony search` now understands its own query language.** The parser lived
  under `tui/`, so `pony search "from:alice"` searched for the literal text
  `from:alice` while typing the same thing at `/` in the TUI did a sender
  search. Both go through one parser now.

- **Recipients with a comma in their name are no longer split in two.** A
  display name containing a comma is quoted by the sending client
  (`"Doe, John" <j@example.com>`). Replying to such a message split the
  recipient at the comma, producing two broken half-addresses, and accepting
  a contact completion after one could overwrite it.

### Changed

- **The composer no longer decides how a reply is assembled.** Which
  identity sends it, how the subject is prefixed, which recipients survive a
  reply-all and how the message threads were inlined at each of the five
  entry points that open the composer, so the same identity fallback and
  Markdown-default lookup were repeated five times and a rule added to one
  was missing from the others. The composer now asks `pony.composer` for a
  `DraftSpec` and renders it. No behaviour changes.

- **The local-mutation sync contract has one implementation.** Recording a
  local change means rewriting the message's index row in a specific way —
  there is no pending-operations table, so the exact field set *is* the
  contract the sync planner reads. The "arrived in a folder" rewrite was
  open-coded in three places and the "moved to a folder" rewrite in two, so
  the contract held only as well as the least careful copy. Both now live in
  `pony.mailbox_ops`. No behaviour changes.

- **Account lookup and mirror construction have one implementation.** The
  CLI and the MCP server carried byte-identical mirror factories under
  different names, and "the IMAP account called X" was written three
  different ways across the CLI, the sync engine and the TUI. All of it now
  lives in `pony.accounts`. No behaviour changes; the duplication is the
  same shape as the bugs that came from splitting one rule across several
  copies.

- **Saved attachment filenames are cleaned the same way everywhere.** The
  reader, the save dialog and `pony message attachment` each had their own
  rules, so the same attachment could be written under different names
  depending on which one you used. Characters Windows rejects (`<>:"|?*`)
  are now replaced on every route, not just some, and a very long filename
  is capped.

- **`pony local-summary` no longer shows a Pending column.** It queried a
  `pending_operations` table that the current design removed — pending work
  is `uid IS NULL` on the index row — so the column was always empty.

- **A bare search word now matches the subject as well as the body.** It
  previously searched the body alone in the TUI, so a message titled
  "Invoice #3" did not come up for `invoice`. Use `body:invoice` to search
  the body only — which is what that prefix is for.

- **Messages now open on command, not on cursor movement.** Moving the row
  cursor in the message list — with the arrow keys or `n`/`p` — used to open
  the reader, take focus, and mark the message read. That made it impossible to
  browse a folder without reading every message you passed over, and because
  the reader took focus, the arrow keys then scrolled it instead of moving the
  cursor. The reader now starts closed and opens only on `Enter`; `Esc`/`q`
  closes it and returns focus to the list. With a message open, `n`/`p` still
  step through messages and keep the reader open.

## [0.8.0] - 2026-06-24
### Fixed

- **Folder `include` no longer acts as a global whitelist**: a non-empty
  `[accounts.folders] include` list previously restricted sync to *only* the
  listed folders, silently freezing every other folder (INBOX included).
  `include` is now correctly an exception list for `exclude` — folders matched
  by neither list still sync. To sync only a chosen set, exclude everything
  (`exclude = [".*"]`) and list the wanted folders in `include`.

## [0.7.0] - 2026-06-04

### Security

- **Terminal escape injection via email headers**: `_escape()` in the message
  view stripped Rich markup openers (`[`) but not C0/C1 control characters.
  A `Subject` or `From` header containing ANSI escape sequences (e.g.
  `ESC[2J`) could corrupt terminal state. All control characters except tab,
  LF, and CR are now stripped before display. The same sanitisation applies to
  `Subject`, `Date`, `Content-Type`, and all fields in the contact detail
  screen.
- **Path traversal in attachment save**: `save_attachment()` used the raw
  `Content-Disposition` filename to build the output path without sanitisation.
  A crafted filename such as `../../.bashrc` could write outside the downloads
  directory. Filenames are now stripped to their base component via `Path.name`
  with control characters removed, and every output path is verified with
  `is_relative_to(dest)` before writing.
- **NUL-byte format-sentinel injection**: the renderer uses `\x00` as an
  internal delimiter for bold / italic / underline sentinels. A plain-text body
  with embedded NUL bytes, or an HTML body using `&#0;` entities, could inject
  spurious formatting into the TUI. NUL bytes are now stripped at both decode
  sites (text/plain payload and HTML character data).

### Added

- **Standalone EML file viewer**: `pony view <file.eml>` opens any RFC 5322
  file in a full-screen message viewer. Invoking Pony with a bare filename
  (`pony message.eml`) does the same without an explicit subcommand. When an
  email attachment is of type `message/rfc822`, opening it pushes a nested
  viewer on the same stack — `q` returns to the parent message — rather than
  delegating to the OS.
- **Forward as attachment**: forwarding a message now seeds the draft with the
  source message attached as a removable `.eml` file, so the original arrives
  intact for the recipient.
- **Save message to disk** (`s`): a two-step dialog lets you choose what to
  save (body as Markdown, individual attachments, with editable filenames) and
  where. A `New Folder` button in the directory picker creates directories on
  the fly.
- **`pony folder dedup`**: find and eliminate duplicate messages in a folder
  (same `Message-ID` header). Without `--apply` it is a dry-run; with
  `--apply` it marks losers `TRASHED` for the next sync to expunge. The winner
  in each group is the copy with the most informative flag set.
- **`pony folder mirror`**: copy all messages from one folder into another,
  replacing its contents. Writes `uid=NULL` index rows so the next
  `pony sync` uploads them to the destination account via `APPEND`.
- **Rich-text formatting from HTML emails**: bold (`<b>`/`<strong>`), italic
  (`<i>`/`<em>`), underline (`<u>`), and strikethrough (`<s>`/`<del>`) are
  preserved in the TUI message view. Plain text, CLI, and MCP paths see clean
  text with no sentinels.
- **Terminal window title**: the terminal emulator's title bar reflects the
  current context — `Pony Express — account/folder` while reading, the app
  name while composing. The original title is restored on exit.
- **Clickable links in message body**: web links (`http://`, `https://`) render
  as a `[link↗]` token; clicking opens a dialog (Open / Copy / Cancel).
  `mailto:` links render as `[✉]` and prefill the composer's To field.
- **Composer `Alt+letter` shortcuts**: `Alt+S` send, `Alt+A` attach, `Alt+E`
  external editor, `Alt+M` toggle Markdown mode. `Ctrl+X`, `Ctrl+C`, and
  `Ctrl+V` now work as cut / copy / paste in the body and address fields.
- **Mass-deletion confirmation**: when sync detects >20% server-side deletions
  in a folder the CLI and TUI show a `[CONFIRM: would delete N of M (Z%)]`
  annotation and a warning. The plan is held until the user explicitly confirms.
- **Textual theme selection**: set `theme = "nord"` (or any Textual theme name)
  in `config.toml`. `--theme NAME` overrides for a single session;
  `--list-themes` prints all available names.

### Fixed

- **Cc recipients split at commas inside RFC 2047 display names**: reply and
  forward were calling `getaddresses()` on a decoded string, which split
  `"García Ripoll, Juan José" <addr>` into two phantom recipients. The
  structured header API (`field.addresses` on raw bytes) is used instead.
- **Compose: missing display name prompts the user**: when the selected account
  has no `full_name` in config and no matching contact, the contact editor
  opens on mount so the user can set their name before the first send.
- **Contacts harvest stores email address as display name**: when a mail client
  emits the address as its own display name (`"alice@example.com"
  <alice@example.com>`), the harvested contact now gets a blank display name
  so a later harvest with a real name can overwrite it.
- **Contacts FTS index lost after editing name**: a double-tombstone bug in the
  `contacts_au` trigger and `CREATE TRIGGER IF NOT EXISTS` silently blocking
  corrected trigger bodies caused updated contacts to vanish from autocomplete.
  Triggers are dropped and recreated on every startup.
- **Sync resurrects locally-trashed messages on server flag changes**: the C-2
  conflict path was restoring `TRASHED` rows whenever the server's flags
  changed since the last sync (e.g. `\Seen` set by an IMAP FETCH). `PushDeleteOp`
  now runs unconditionally for `TRASHED` rows in writable folders.
- **mbox: O(N) rewrites on bulk delete**: each `delete_message` call was
  immediately flushing the mbox, causing N full rewrites for N deletions in one
  sync cycle. Writes are now batched and flushed once at the end of the cycle.
- **Dedup TOCTOU**: `run_dedup_folder` now holds a single SQLite transaction
  across both the read snapshot and the mark-trashed writes, closing the window
  where a concurrent sync could alter rows in between.
- **Ctrl-C safety**: Maildir's `ThreadPoolExecutor` is drained on exit so
  in-flight async writes are never abandoned. Config writes use a
  tmp-then-replace pattern to prevent truncation on interrupt.
- **Cold-start local rescan**: `rescan_local_account` was materialising full
  `IndexedMessage` rows just to read each `storage_key`. A lean
  `list_folder_storage_keys` two-column query replaces the full hydration.

### Changed

- **Message list: async streaming**: folder contents load in batches of 200
  rows via a background worker, keeping the UI responsive during the SQL fetch.
  Opening a second folder cancels any in-flight load.
- **HTML-to-text rendering**: paragraph-level tags (`p`, `div`, `h1`–`h4`,
  `ul`, `ol`, `table`) insert blank separators so consecutive block elements
  produce readable spacing. Inline `<br>` and list items are handled
  separately. Whitespace runs collapse to a single space.
- **Composer attachment bar**: the single-line attachments bar is replaced with
  per-file rows, each with a remove button.
- **Unread counts 30× faster at startup**: a new covering index on
  `(account_name, local_status, folder_name, local_flags)` lets
  `unread_counts_by_folder` serve from the index B-tree without heap reads.
  Measured: 0.44 s → 0.019 s on a 115 k-row account.
- **Sync plan formatting unified**: `format_plan_detail` / `format_plan_summary`
  in `sync.py` replace the previously duplicated logic in `sync_confirm_screen.py`
  and `cli.py`. Both surfaces now share one implementation with consistent
  labels and full op coverage.
- **Silent no-activity accounts and folders**: the CLI post-sync summary and
  TUI notification omit accounts and folders where nothing changed.

## [0.6.0] - 2026-04-20
### Fixed

- **Folder-list open is 4× faster on big folders**: the message-list
  panel was calling ``list_folder_messages`` — which materialises a
  full ``IndexedMessage`` per row (three datetime parses, three
  flag-set reconstructions, plus recipients / cc / body_preview /
  base_flags / server_flags / extra_imap_flags / trashed_at /
  synced_at that the list never displays).  The panel now stores a
  new narrow ``FolderMessageSummary`` projection populated by
  ``IndexRepository.list_folder_message_summaries``, which selects
  only the ten columns the list renders and pushes the ACTIVE filter
  and ORDER BY into SQL.  On a 17,504-row folder this took the
  DB+parse portion of ``load_folder`` from ~1268 ms to ~300 ms.
  Action paths (flag / trash / archive / copy / move / reply /
  forward) re-fetch the full ``IndexedMessage`` on demand via
  ``get_message``, so nothing round-trips a stripped row back into
  ``upsert_message``.
- **Folder-panel unread counts computed in SQL**: the tree was
  calling ``list_folder_messages`` once per folder and materialising
  every ``IndexedMessage`` row (datetime parsing, flag-set
  construction) just to count unread.  For a 113k-row account this
  took ~6 s per refresh.  Replaced with a single ``GROUP BY`` query
  (``IndexRepository.unread_counts_by_folder``) — same information,
  ~900 ms for that same account, no Python row construction.
- **Garbled sync progress output**: the CLI progress callback used
  ``\r<msg>`` to overwrite the running per-message counter but never
  cleared the line before printing the per-folder completion message,
  so output like ``Listas.quinfog: 2559/2559`` and
  ``Listas.quinfog: 2559 fetched, 0 flag updates`` would concatenate
  into one line.  Both branches now prepend ``\r\033[K``
  (carriage-return + ANSI erase-to-end-of-line) so each message starts
  from a clean slate.

### Added

- **Scoped `pony reset --account NAME`**: reset can now target a single
  account instead of wiping the whole index and every mirror.  The
  scoped path drops only that account's index rows (via
  ``IndexRepository.purge_account``; FTS rows follow through the delete
  triggers), removes its mirror directory, and clears its entry from
  ``local_scan_state.json`` so the next startup re-scans from scratch.
  Credentials and other accounts are left intact.  Useful when one
  account's sync state has gone out of sync with its mirror (e.g. an
  interrupted sync that updated ``folder_sync_state`` before writing
  mail) and you want to rebuild it without re-entering passwords or
  losing data for your other accounts.
- **Centered keyboard-shortcut help panel (F1)**: Textual's built-in
  command palette (the side panel at `ctrl+p`) is disabled; `F1` now
  opens a compact, centered modal listing every TUI keybinding
  grouped by category (Navigation / Compose / Folders / Contacts /
  Messages / Attachments).  Dismiss with `F1`, `Esc` or `q`.
- **Local accounts appear in the TUI folder tree**: `FolderPanel`
  was discovering folders from `folder_sync_state` rows, which the
  sync engine never writes for local accounts — so local-account
  subtrees were invisible even though the mirror was fully populated.
  The panel now discovers folders from `mirror.list_folders` first
  (the single source of truth for both IMAP and local accounts) and
  still honours sync-state entries as a secondary source so empty
  remote folders show up before any mail has arrived.
- **mtime-cached local-mirror rescan**: startup was scanning every
  folder of every local account even when nothing had changed — a big
  cost for mbox archives, where ``list_messages`` walks the whole
  file.  The rescan now stats each folder's mtime and skips folders
  whose mtime hasn't advanced since the last scan.  Maildir uses
  ``max(cur.mtime, new.mtime)``; mbox uses the ``.mbox`` file's mtime.
  The per-account, per-folder mtime cache lives in
  ``<data_dir>/local_scan_state.json``; a missing or corrupt file
  self-heals by falling back to a full scan on the next run.  When all
  folders are cache-hits the startup line becomes ``[acc] Local mirror
  unchanged (all folders cached).``  A new
  ``MirrorRepository.folder_mtime_ns`` method backs the check.
- **Send-capable local accounts**: local accounts can now carry an
  optional `[smtp]` block (plus their own `username` /
  `credentials_source` / `password` / `password_command`) to send
  outgoing mail without needing a paired IMAP account.  The composer's
  "From:" dropdown now shows any account whose `can_send` predicate
  returns True — IMAP accounts (always), or local accounts with SMTP
  configured.  Filters that previously keyed off `isinstance(a,
  AccountConfig)` now use the semantic `account.can_send` instead.
- **Folder creation on local accounts**: the TUI `N` action no longer
  refuses on local accounts — the mirror backends implement
  `create_folder` regardless of account type.  The post-create
  notification is "Folder … created locally; run sync to propagate."
  for IMAP accounts and just "Folder … created locally." for local
  accounts (there is nothing to push).

### Changed

- **Breaking: TOML schema version 2.** The config file must now
  declare `config_version = 2` at the top level — `load_config`
  rejects files that omit it or carry a different value, rather than
  silently migrating.  SMTP settings move from the flat
  `smtp_host` / `smtp_port` / `smtp_ssl` keys into a nested
  `[accounts.<name>.smtp]` table with `host` / `port` / `ssl` keys.
  Updating existing configs is mechanical:

  ```toml
  # before
  smtp_host = "smtp.example.com"
  smtp_port = 465
  smtp_ssl  = true

  # after
  config_version = 2

  [accounts.personal.smtp]
  host = "smtp.example.com"
  port = 465           # optional; defaults to 465 when ssl=true, 587 otherwise
  ssl  = true          # optional; defaults to true
  ```

  See `config-sample.toml` for the full shape.  The same nested form is
  used for optional SMTP blocks on local accounts.
- **`pony.smtp_sender.send_message` signature**: now takes explicit
  keyword arguments `smtp: SmtpConfig`, `username: str`, `password: str`,
  `msg: EmailMessage` instead of an opaque `AccountConfig`.  The
  composer resolves these from whatever account is selected in the
  "From:" dropdown, so both IMAP and local-with-SMTP accounts share
  one send path.

## [0.5.0] - 2026-04-19
### Added

- **Accent- and case-insensitive full-text search via FTS5**: message
  and contact search was broken for any locale with non-ASCII letters
  because SQLite's built-in case folding only covers ASCII — so `maria`
  never matched `María`. The LIKE-based query paths are gone; search
  now runs against FTS5 virtual tables tokenised with
  `unicode61 remove_diacritics 2`, which folds both case and diacritics
  by construction. Applies to `pony search`, the TUI search dialog, the
  contacts browser, and the MCP `search_messages` / `search_contacts`
  tools.
- **Guided recovery flow on index-schema mismatch**: opening an older
  index (schema v1) with a newer binary used to abort with a bare
  error. `pony` now explains the three recovery steps (export contacts,
  delete index + mirrors, resync) and offers to perform the first two
  automatically, defaulting to **No**. Contacts are snapshotted to
  `<data_dir>/contacts-backup-<UTC-timestamp>.bbdb` via a new
  `load_contacts_for_backup()` entry point that reads directly from the
  mismatched DB.
- **Folder browser: unread indicator + hierarchical display**:
    - Folders whose messages are all read are rendered dim; folders
      with unread messages are rendered bright.  A synthetic parent
      (see below) follows the same rule based on whether any
      *descendant* has unread, so you can tell an account has
      something new without expanding its subtree.
    - Dotted / slashed folder names like ``Archives.2026`` or
      ``Lists/Unions`` are displayed as nested subtrees
      (``Archives`` → ``2026``).  The delimiter (``.`` or ``/``) is
      detected per-folder-name, which handles both Dovecot and Cyrus
      server conventions without configuration.  The stored name on
      the server, in the mirror, and in the index is unchanged — this
      is purely a display-side transformation.  When both a parent
      folder (e.g. ``Archives``) and its nested child
      (``Archives.2026``) exist on the server, the parent is
      selectable and shows its own unread count with the child nested
      beneath it.
- **Per-attachment retrieval on CLI and MCP**: both surfaces now let
  you pull a single attachment's bytes, not just see that attachments
  exist.
    - `pony message get` now lists every attachment (index, filename,
      content-type, size) after the metadata block when the message
      body is locally available — previously only an `Attach.: yes/no`
      line.
    - New `pony message attachment <account> <folder> <message-id>
      <index>` writes the bytes to the attachment's own filename in
      cwd, or to `-o PATH`, or to stdout via `--stdout`.  Refuses to
      clobber an existing file unless `-f/--force` is passed.
    - MCP `get_message` now carries the same `attachments` array as
      `get_message_body` (when the mirror holds the bytes) so MCP
      clients can discover what's available without pulling the full
      body.
    - New MCP `get_attachment(account, folder, message_id, index)`
      tool returns `{filename, content_type, size_bytes, data_base64,
      text?}`.  `data_base64` is always present (transport-safe for
      any attachment type); `text` is added for `text/*` attachments
      so agents can read them without base64-decoding on the client
      side.  Tool docstrings steer callers to `get_attachment` from
      `get_message` / `get_message_body`.
    - Internals: the MIME-walking logic that used to live in the TUI
      (`MessageViewPanel.save_attachment`) is extracted into a shared
      `extract_attachment(raw, index)` helper in `message_renderer`;
      CLI, MCP and TUI now share one indexing contract.
- **Move a message to another folder (`M`)**: new TUI action.  For
  same-account moves the mirror file is renamed in place and the index
  row switches folders with `uid=NULL` — Message-ID is preserved and
  the next sync emits `UID MOVE` server-side.  For cross-account moves
  there's no atomic IMAP primitive, so the operation decomposes into
  cross-account copy (MID preserved) + retire source: IMAP sources are
  marked `TRASHED` so the next sync `EXPUNGE`s them, local sources are
  deleted outright.  Target-first ordering means an interruption
  leaves a duplicate, not a loss.  Guards refuse moves out of or into
  read-only folders, and into folders excluded from sync.
- **Copy a message to another folder (`C`)**: new TUI action, modelled
  on archive. Opens a folder picker spanning every account in the
  config (including local accounts, which the main folder panel hides),
  copies the raw bytes into the chosen target's mirror, and inserts a
  `uid=NULL` index row so the next sync pushes the copy server-side
  via `APPEND`. Multi-select works: every marked row is copied.
  Same-account copies rewrite `Message-ID` to a synthetic
  `<pony-copy-*@pony.local>` id so the sync planner doesn't mistake
  the duplicate for a move (cross-folder identity is keyed on MID and
  multi-folder identity is a deferred feature). Cross-account copies
  preserve the original `Message-ID` — accounts are independent
  identity namespaces, so a true copy keeps IMAP thread integrity
  intact.
- **Automatic mirror rescan for local accounts on TUI startup**: local
  accounts (`account_type = "local"`) have no sync step, so files added
  or removed in the mirror by external tools (offlineimap, getmail,
  procmail, Emacs/Gnus) never reached the SQLite index. `pony tui` now
  reconciles the delta before the reader opens — new files are
  projected and indexed, rows whose files vanished are pruned, and
  pending-append rows with empty `storage_key` are preserved so the
  sync engine can still push them upstream. A per-folder liveness
  line, an announcement of the planned work, and a per-item progress
  bar are rendered on stderr so startup is never silent, even on
  large mbox archives.

### Changed

- **Index schema bumped to version 2. Existing v1 databases refuse to
  open.** Detected via `PRAGMA user_version` with a legacy-table
  sentinel so DBs that predate schema stamping are still flagged. The
  in-place migration is intentionally deferred; the guided reset above
  is the recovery path. Users upgrading from 0.4.x will be prompted on
  first run.
- **`body_preview` removed from CLI and MCP responses.** `pony message
  get` no longer prints a `Preview:` block, and MCP `search_messages` /
  `get_message` no longer include `body_preview` in the returned dict.
  The index is now pure metadata; callers that need body text fetch it
  from the mirror via `pony message body` or MCP `get_message_body`.
  This keeps the FTS5 index lean and removes a redundant, lossy copy
  of the body. The 4000-byte per-MIME-part cap on projected previews
  is also gone; a 256 KB byte-safe cap is applied once on the final
  collapsed text.

### Fixed

- **RFC 2047 encoded-words with unknown charset labels** (e.g.
  `=?x-unknown?Q?…?=`) no longer abort mbox import. Python's
  `bytes.decode` raises `LookupError` on unregistered codec names —
  `errors="replace"` only handles bad bytes inside a *known* codec —
  so one malformed header could tank the whole ingest.
  `_decode_header` now falls back to latin-1 (a total mapping that
  never fails) when the declared charset is unknown, yielding a
  lossless best-effort string instead of crashing.

## [0.4.0] - 2026-04-18
### Fixed

- **Mirror retrieval for IMAP-synced mail**: the `MirrorRepository`
  protocol silently required `MessageRef.message_id` to equal the
  backend's on-disk storage key. For messages ingested from IMAP,
  that field holds the RFC 5322 `Message-ID` header instead; the real
  storage key lives on `IndexedMessage.storage_key`. Every caller that
  did not apply the kludge of rebuilding a `MessageRef(message_id=
  storage_key)` silently failed:
    - `pony rescan` counted every synced message as "missing" and never
      refreshed its projection.
    - `pony message body` and MCP `get_message_body` returned *"not
      found in mirror"* / `null` for every synced message.
    - `PushDeleteOp` silently no-opped the mirror delete; sync removed
      the index row but left the file behind, so mirrors grew
      unbounded on every archive.
    - The retention-based trash purge hit the same bug.
- **HTML `<style>` / `<script>` content in body previews** ([0.3.x
  regression]): the previous regex-only tag stripper left the CSS rules
  from `<style>` blocks and Outlook conditional comments as literal
  preview text. New `pony.html_sanitize` module strips comments (including
  conditional comments), `<head>`, `<style>`, `<script>`, and `<noscript>`
  blocks before tag removal, and decodes HTML entities.
- **Sync deadlock on folder transitions**: `_execute_folder_plan` ran a
  background producer thread that called `session.fetch_messages_batch`
  while the main consumer thread concurrently called other
  `session.*` methods on the same `imapclient` / `imaplib` session.
  `imaplib` is not thread-safe; two threads racing one socket
  occasionally interleaved commands (e.g. two `SELECT INBOX`s with
  consecutive tags) and deadlocked `imaplib`'s tag dispatcher. The
  TUI would then freeze with `Q` unable to cancel. Fixed by
  restructuring per-folder execution into two phases: Phase 1 runs
  session-free ops (`FetchNewOp`, `ServerDeleteOp`, `ServerMoveOp`,
  `PullFlagsOp`, `MergeFlagsOp`, `LinkLocalOp`, `RestoreOp`) with the
  producer holding exclusive use of `session`; Phase 2 runs
  session-touching ops (`PushFlagsOp`, `PushDeleteOp`, `PushMoveOp`,
  `PushAppendOp`, `ReUploadOp`) serially on the main thread after the
  producer has joined. The producer is now the sole thread that ever
  touches the session while it is running.

### Changed

- **`MirrorRepository` protocol**: now keys every method off the
  backend's own `storage_key` (the maildir filename or mbox integer)
  instead of a `MessageRef`. `store_message`, `list_messages`, and
  `move_message_to_folder` return `str` storage keys rather than
  synthetic `MessageRef`s. The layering is now honest: RFC 5322
  identity is an index-side concern; mirror methods do not see it.
- **`SqliteIndexRepository.purge_expired_trash`** now returns
  `list[tuple[FolderRef, str]]` so callers can clean the mirror.
- **TUI `R` / `u` are now explicit set/clear**: pressing `R` always
  marks the target(s) as read; `u` always marks them unread.  (`R`
  previously toggled `SEEN`, which is inconsistent with its label
  and would produce chaotic results on mixed-state bulk selections.)
  `!` still toggles `FLAGGED`.
- **Shared TUI key bindings**: `src/pony/tui/bindings.py` now holds
  `MARK_BINDINGS` (`m` / `Shift+Down` / `Shift+Up`) and
  `MOTION_BINDINGS` (`n` / `p` / `<` / `>`), used by both the contacts
  browser and the messages panel.

### Added

- **Embedded MCP server**: add `[mcp]` to `config.toml` to have the MCP
  HTTP server start automatically in a background thread when `pony tui`
  launches. A TUI notification shows the URL on startup. Recommended for
  users who keep the TUI open and want simultaneous MCP client access
  without managing a separate process.
- **`pony rescan [account]`** CLI command: re-project every indexed
  message from local mirror bytes. Refreshes cached fields (sender,
  recipients, subject, body_preview, has_attachments, received_at)
  without re-downloading from IMAP. Preserves all sync state.
- **`pony folder list [account]`**, **`pony message get`**, **`pony
  message body`**: CLI counterparts to the existing read-only MCP
  tools. `folder list` shows indexed counts and last-sync status per
  folder.
- **Richer MCP `list_folders` output**: each folder entry now includes
  `message_count`, `highest_uid`, and `synced_at` (matching what the
  CLI displays).
- Regression tests pinning the mirror identity contract: a conformance
  case verifies the returned storage_key is distinct from the RFC 5322
  Message-ID; sync tests round-trip a synced message through
  `mirror.get_message_bytes` and verify `PushDeleteOp` plus the
  retention purge actually remove mirror files.
- **Multi-select in the messages panel**: `m` / `Shift+Down` /
  `Shift+Up` mark rows (the icon cell shows `*` while marked,
  replacing the normal `!` / `+` / blank glyph — no new column).
  The existing action keys `R` / `u` / `!` / `d` / `A` act on every
  marked row when any are marked, falling back to the cursor row
  otherwise.  Marks clear on folder switch, search entry/exit, and
  after any bulk action.  Bindings mirror the contacts browser.

## [0.3.0] - 2026-04-17
### Added

- **Standalone executables with bundled documentation**: each release now
  ships two artifacts per platform — a platform installer and a portable
  archive suitable for Homebrew, Scoop, or similar package managers.
    - **Windows**: Inno Setup `.exe` installer (with optional PATH
      registration) and a portable `.zip`.
    - **macOS**: drag-to-Applications `.dmg` and a portable `.tar.gz`.
    - **Linux**: self-contained `.AppImage` and a portable `.tar.gz`.
- **Offline documentation**: the pre-built MkDocs HTML site is bundled
  inside the binary via PyInstaller's `--add-data`. `pony docs` opens
  the bundled docs in the default browser; falls back to the GitHub Pages
  URL when running from source.
- **`pony docs` command**: open the documentation without leaving the
  terminal.
- **MCP server** (`pony mcp-server`): exposes read-only mail operations as
  MCP tools for use with any local or networked MCP client. Tools:
  `search_messages`, `list_folders`, `list_messages`, `get_message`,
  `get_message_body`, `search_contacts`, `get_sync_status`. Runs over
  stdio by default (local use); pass `--port N` for Streamable HTTP
  (Docker / remote deployments). HTTP mode is compatible with running
  `pony tui` in a separate process. New runtime dependency: `mcp>=1.0`.
- **`scripts/build.py`**: cross-platform local build script. Run with
  `uv run python scripts/build.py [--installer] [--skip-tests]
  [--skip-docs]`. Artifacts land in `artifacts/`.
- **`pony.spec`**: PyInstaller spec file controlling what is bundled
  (docs, config sample, platform icon). Replaces the ad-hoc command
  previously generated inline by the CI workflow.

### Changed

- **`release-build.yml`** modernised: switched from bare `pip install` to
  `uv sync`; MkDocs site is built before PyInstaller so docs are always
  bundled; Inno Setup is installed via Chocolatey on Windows runners;
  deprecated `actions/upload-release-asset@v1` replaced with
  `gh release upload`.
- **`pyproject.toml`**: added `[dependency-groups] build` group containing
  `pyinstaller>=6.0`. Install with `uv sync --group build`.

## [0.2.0] - 2026-04-17

### Added

- **Archive action**: press ++shift+a++ in the TUI to move the selected
  message into the account's archive folder. Configure with
  `archive_folder = "..."` on any IMAP account. The move is applied
  immediately in the local mirror and index; the next sync pushes it to
  the server. The archive folder is created on the server automatically
  on first use via the same machinery that handles manual folder
  creation.
- **New folder action**: press ++shift+n++ in the TUI to create a folder
  in the current account's local mirror. The next sync compares local
  mirror folders against server folders and issues `IMAP CREATE` for any
  folder that exists only locally. Deletion of folders is intentionally
  not supported.
- **Generalised local-move sync**: `uid IS NULL` on an index row is now
  the canonical signal that a row must be pushed to the server. The sync
  planner introduces three new operation types that cover archive and
  any future local mutation that round-trips through sync:
    - `PushMoveOp` — run `UID MOVE` (RFC 6851) or `UID COPY` +
      `\Deleted` + `EXPUNGE` when a local pending row is in a different
      folder than the server's current location.
    - `PushAppendOp` — `APPEND` the mirror bytes when the server has no
      copy of the message anywhere.
    - `LinkLocalOp` — adopt a freshly-assigned server UID into the
      existing pending row, no refetch, no duplicate mirror file.
- **Local-only folders propagate upstream**: the planner diffs mirror
  folders against server folders at the top of the execution pass; any
  folder present only locally and passing the sync policy gets a
  server-side `CREATE` before per-folder ops run. `AccountSyncPlan`
  gains a `creates` field.
- `MirrorRepository.move_message_to_folder()` for cross-folder relocation
  of mirror bytes (rename in Maildir; copy-and-delete in mbox).
- `MirrorRepository.create_folder()` for creating empty mirror folders
  (idempotent).
- `ImapClientSession.move_message()` in the session protocol, with RFC
  6851 `UID MOVE` fast path and a compatible fallback.
- `ImapClientSession.create_folder()` (idempotent).
- **Application icon**: a coral pony-head + envelope mark ships under
  `icons/` as `.png`, `.svg`, `.ico` (Windows), and `.icns` (macOS).
  Release builds embed the platform-appropriate icon via PyInstaller's
  `--icon` flag; the MkDocs site uses it as the header logo and
  favicon; the README displays it above the title.

### Changed

- Release workflow: CHANGELOG.md is now the source of truth for the
  release version. Write a new undated `## [X.Y.Z]` heading and trigger
  the workflow; it propagates the version to `pyproject.toml` and
  `version.py`, stamps the date, and tags. The only guard is that the
  tag `vX.Y.Z` must not already exist.
- Sync algorithm documentation (`ai/SYNCHRONIZATION.md` and
  `docs/synchronization.md`) updated to describe the `uid IS NULL`
  signal, the new operation types, and the local-move flow. Conflict
  taxonomy gains C-9 for pending local moves.

## [0.1.0] - 2026-04-17
First feature-complete release of Pony Express.

### Added

- **IMAP sync engine**: two-pass plan/execute architecture with three-way flag
  merge, mass-deletion protection (20% threshold), UIDVALIDITY reset handling,
  and per-folder SSL/port configuration.
- **Maildir and mbox storage**: per-account configurable local mirrors with
  shared conformance tests across both backends.
- **SQLite index**: unified message table with full-text search across sender,
  recipients, subject, and body; case-sensitive and case-insensitive modes;
  sync checkpoints and pending operations.
- **Batched SQLite transactions**: `connection()` context manager with
  thread-local reuse and reentrant nesting for efficient bulk operations.
- **Terminal UI (Textual)**: three-pane reader (folder list, message list,
  message preview) with screen-specific keybinding isolation.
- **Composer**: reply, forward, compose from scratch; `ctrl+x` prefix chord
  for send, attach, external editor, Markdown toggle, cancel.
- **Markdown composition**: `ctrl+x m` toggle per message; produces
  `multipart/alternative` (plain Markdown source + rendered HTML) via
  `markdown-it-py`.
- **Search**: query parser supporting `from:`, `to:`, `cc:`, `subject:`,
  `body:`, `case:yes`, bare words, and quoted phrases; search dialog in TUI
  scoped to folder or account.
- **SMTP sending**: SSL and STARTTLS support; sent/draft folder auto-discovery;
  failure recovery with draft save option.
- **Person-centric contacts**: multiple emails per contact, aliases, affix,
  organization, notes; auto-harvest from To/Cc during sync; ranked
  autocomplete in composer.
- **Contacts browser/editor**: DataTable with search, mark, delete, merge;
  edit screen with all fields; detail view with `Enter`.
- **BBDB import/export**: bidirectional sync with Emacs BBDB v3 files;
  `bbdb_path` config option for auto-sync on `pony sync`; smart merge by
  email matching.
- **Sync progress reporting**: `ProgressInfo` dataclass with per-folder and
  per-operation callbacks; TUI progress bar; CLI counter line.
- **Diagnostics**: `pony doctor` checks Python version, config, index DB,
  mirror paths, mirror integrity (orphan files, stale index rows), and
  optional dependencies.
- **Four credential backends**: plaintext, environment variable, external
  command, OS-encrypted blob (DPAPI on Windows, PBKDF2+SHAKE-256 on
  Linux/macOS).
- **Cross-platform support**: `pathlib.Path` throughout, XDG/APPDATA/
  LOCALAPPDATA resolution, `_sanitize_for_path` for unsafe characters.
- **CLI commands**: `pony tui`, `pony sync`, `pony compose`, `pony search`,
  `pony doctor`, `pony server-summary`, `pony local-summary`, `pony reset`,
  `pony config edit`, `pony account add`, `pony account set-password`,
  `pony contacts browse/search/show/export/import`, `pony --version`.
- **HTML rendering**: style and script block stripping for clean plain-text
  display of HTML-only emails; `w` key opens full HTML in browser.
- **Documentation**: MkDocs Material site with configuration reference, CLI
  reference, TUI guide, composer guide, contacts guide, sync overview,
  architecture overview, and development guide; automated GitHub Pages
  deployment.
- **Release automation**: PyInstaller-based multi-platform builds (Linux,
  macOS, Windows) triggered by GitHub releases.
[0.1.0]: https://github.com/juanjosegarciaripoll/pony/releases/tag/v0.1.0
[0.2.0]: https://github.com/juanjosegarciaripoll/pony/releases/tag/v0.2.0
[0.3.0]: https://github.com/juanjosegarciaripoll/pony/releases/tag/v0.3.0
[0.4.0]: https://github.com/juanjosegarciaripoll/pony/releases/tag/v0.4.0
[0.5.0]: https://github.com/juanjosegarciaripoll/pony/releases/tag/v0.5.0
[0.6.0]: https://github.com/juanjosegarciaripoll/pony/releases/tag/v0.6.0
[0.7.0]: https://github.com/juanjosegarciaripoll/pony/releases/tag/v0.7.0
[0.8.0]: https://github.com/juanjosegarciaripoll/pony/releases/tag/v0.8.0
[1.0.0]: https://github.com/juanjosegarciaripoll/pony/releases/tag/v1.0.0
