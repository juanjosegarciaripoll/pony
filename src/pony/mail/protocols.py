"""Service and repository protocols."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol

from .domain import (
    AccountConfig,
    Contact,
    FlagSet,
    FolderMessageSummary,
    FolderQuickStatus,
    FolderRef,
    FolderSyncState,
    IndexedMessage,
    MessageFlag,
    MessageRef,
    PendingPush,
    SearchQuery,
    SlowPathRow,
)


class MirrorRepository(Protocol):
    """Interface for local mirror backends.

    Methods key off a ``storage_key`` — the backend's own identifier for
    one stored message (maildir filename, mbox integer, etc.).  The mirror
    layer is intentionally unaware of RFC 5322 ``Message-ID`` headers;
    that identity is an index-side concern represented by
    :class:`MessageRef`.

    Callers that have an :class:`IndexedMessage` pass its
    ``storage_key`` attribute; callers that have just created a message
    via :meth:`store_message` already hold the returned storage_key.
    """

    carries_handles: bool
    """Whether a storage_key from this backend can carry a server handle.

    A Maildir filename can (``,V=…,U=…``); an mbox key is a position in
    a file and cannot, which is why :meth:`stamp_uid` is a no-op there.
    ``pony reindex`` rebuilds an index out of those handles, so a
    backend that has none makes the command a no-op worth saying out
    loud rather than a rebuild that quietly recovers nothing.
    """

    def list_folders(self, *, account_name: str) -> Sequence[FolderRef]:
        """Return all folders for one account."""
        ...

    def store_message(
        self,
        *,
        folder: FolderRef,
        raw_message: bytes,
        uid: int | None = None,
        uid_validity: int = 0,
    ) -> str:
        """Store one RFC 5322 message and return its storage_key.

        *uid* / *uid_validity* are the server handle, when it is already
        known.  A backend that can record them in the storage_key should
        — it is what lets the index be rebuilt from the mirror alone.
        """
        ...

    def stamp_uid(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        uid: int,
        uid_validity: int,
    ) -> str:
        """Record a server handle learned after the message was stored.

        Returns the storage_key to use from now on, which may differ.
        Backends that cannot record it return *storage_key* unchanged.
        """
        ...

    def store_message_async(
        self,
        *,
        folder: FolderRef,
        raw_message: bytes,
        uid: int | None = None,
        uid_validity: int = 0,
    ) -> str:
        """Reserve a storage_key now; the bytes may be written later.

        The sync engine's ingest loop uses this so a folder's writes
        overlap instead of serialising, then calls :meth:`flush_writes`
        once at the end.  A backend that writes synchronously satisfies
        this by delegating to :meth:`store_message` — the point of
        declaring it here is that the engine can call it unconditionally
        instead of probing for it and silently taking the slow path.
        """
        ...

    def flush_writes(self) -> None:
        """Complete any writes deferred by :meth:`store_message_async`.

        Must raise if a deferred write failed: the sync engine treats an
        error here as "this folder did not fully land" and declines to
        advance its watermark.  A synchronous backend does nothing.
        """
        ...

    def list_messages(self, *, folder: FolderRef) -> Sequence[str]:
        """Return the storage_keys of every message in the folder.

        In :meth:`storage_order`, so a caller that reads the whole
        folder reads it in one forward pass.
        """
        ...

    def storage_order(self, keys: Iterable[str]) -> tuple[str, ...]:
        """Return ``keys`` in the order they are laid out in storage.

        A ``storage_key`` sorts by the backend's own rules, not as text:
        an mbox key is a decimal position, so ascending position is
        ascending byte offset, while ``sorted`` on the text puts ``"10"``
        before ``"2"`` and walks the file at random.

        :meth:`list_messages` already answers in this order; this is for
        a caller that has done set arithmetic on the result and lost it.
        """
        ...

    def get_message_bytes(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        message_id: str = "",
    ) -> bytes:
        """Return raw RFC 5322 message bytes."""
        ...

    def set_flags(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        flags: frozenset[MessageFlag],
    ) -> None:
        """Update local flag state."""
        ...

    def delete_message(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
    ) -> None:
        """Delete a message from local mirror storage."""
        ...

    def compact_folder(self, *, folder: FolderRef) -> dict[str, str]:
        """Reclaim space from deleted messages; report moved storage keys.

        Backends whose deletion is immediate have nothing to reclaim and
        return an empty mapping.  An mbox mirror only marks a message
        deleted, because removing it renumbers the positional keys of
        everything after it, so it needs a separate pass — and that pass
        is the one operation that does renumber, hence ``{old: new}`` for
        every surviving key so the caller can update the index with it.
        """
        ...

    def move_message_to_folder(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        target_folder: str,
    ) -> str:
        """Relocate a stored message to *target_folder*.

        Returns the new storage_key — it may change for backends whose
        keys are folder-scoped (e.g. mbox), and stays the same for
        backends whose keys are globally unique (e.g. maildir).  The raw
        bytes are preserved; flag state remains whatever the original
        file carried.
        """
        ...

    def create_folder(self, *, account_name: str, folder_name: str) -> None:
        """Create an empty folder in the mirror (idempotent).

        A folder that exists only in the local mirror signals intent: the
        sync engine detects the mirror/server mismatch and issues an IMAP
        ``CREATE`` on the next pass.
        """
        ...

    def folder_mtime_ns(self, *, folder: FolderRef) -> int:
        """Return the folder's most recent modification time, in ns.

        The value only needs to be monotonic with real filesystem
        changes inside that folder — callers compare it against a
        previous value to decide whether to re-scan.  Returns ``0``
        when the folder is missing or unreadable; ``-1`` is reserved
        for "unsupported" so callers fall back to a full scan.
        """
        ...


class IndexRepository(Protocol):
    """Interface for metadata index implementations."""

    def connection(self) -> AbstractContextManager[None]:
        """Hold one transaction across a batch of operations.

        What an implementation has to promise:

        * Every repository call made **on this thread** inside the block
          lands in one transaction, and the block's clean exit is what
          commits it.
        * An exception out of the block rolls back what that transaction
          still holds, and raises.  It is allowed to have committed
          earlier parts of the block already -- a long batch has to
          commit as it goes or it grows without bound -- so this is "the
          tail of the block is undone", not "the block is undone".
        * A nested block is a unit of work inside the outer one, and may
          fail and be caught without taking the outer block's work with
          it.  Only the outermost block ends the transaction.
        * Another thread's calls are not in this transaction, and this
          block can neither commit nor roll back their work.

        It is abstract because there is no safe default: a no-op body
        type-checks and then silently drops every one of those promises,
        which is how an implementation would come to report a half-done
        mailbox operation as done.
        """
        ...

    def initialize(self) -> None:
        """Create required schema if it does not exist."""
        ...

    def insert_message(self, *, message: IndexedMessage) -> IndexedMessage:
        """Insert a new row and return it with its assigned ``id``.

        Use for rows that have no row id yet (``message_ref.id == 0``):
        first ingestion from the server, local compose, or pending
        moves not yet persisted.
        """
        ...

    def update_message(self, *, message: IndexedMessage) -> None:
        """Persist changes to an existing row keyed by ``message_ref.id``."""
        ...

    def upsert_message(self, *, message: IndexedMessage) -> IndexedMessage:
        """Insert when ``message_ref.id <= 0``, update otherwise.

        Convenience for call sites that don't care which path applies.
        Returns the row with its (possibly newly assigned) ``id``.
        """
        ...

    def delete_message(self, *, message_ref: MessageRef) -> None:
        """Remove one message row by ``message_ref.id``."""
        ...

    def purge_expired_trash(
        self, *, account_name: str, retention_days: int
    ) -> list[tuple[FolderRef, str]]:
        """Delete trashed messages older than *retention_days*.

        Returns ``[(folder_ref, storage_key), ...]`` so the caller can
        remove the corresponding mirror files.  Only rows with no
        server UID; the rest go through ``PushDeleteOp``.
        """
        ...

    def expire_trash_folder(
        self, *, account_name: str, folder_name: str, retention_days: int
    ) -> int:
        """Mark mail that has sat in the trash folder past its retention.

        Returns how many rows were marked ``TRASHED``, which is what
        hands them to the planner to expunge.
        """
        ...

    def list_indexed_accounts(self) -> list[str]:
        """Return all account names that have data in the index."""
        ...

    def purge_account(self, *, account_name: str) -> None:
        """Remove all data for one account from every table."""
        ...

    def purge_stale_folders(
        self,
        *,
        account_name: str,
        active_folders: frozenset[str],
    ) -> list[str]:
        """Remove sync/server state for folders not in *active_folders*.

        Returns the list of folder names that were purged.
        """
        ...

    def unread_counts_by_folder(self, *, account_name: str) -> dict[str, int]:
        """Return ``{folder_name: unread_count}`` for one account.

        Folders with zero unread are omitted from the mapping; callers
        treat a missing entry as ``0``.  One GROUP BY query, no Python
        row materialisation.
        """
        ...

    def get_message(self, *, message_ref: MessageRef) -> IndexedMessage | None:
        """Return one indexed message by ``message_ref.id``, or None."""
        ...

    def find_messages_by_message_id(
        self,
        *,
        account_name: str,
        message_id: str,
        folder_name: str | None = None,
    ) -> Sequence[IndexedMessage]:
        """Return every row with the given RFC 5322 ``Message-ID:`` value.

        Identity is row-keyed, so a single Message-ID may legitimately
        match multiple rows: an alias delivered the same body twice, a
        message stored both in INBOX and an aggregate folder, etc.
        Callers (CLI, MCP) disambiguate by row id, folder, or
        timestamp.  ``folder_name`` narrows the search; ``None``
        searches the whole account.  Empty Message-IDs never match.
        """
        ...

    def find_pending_matches(
        self,
        *,
        folder: FolderRef,
        sender: str,
        subject: str,
        received_at: datetime,
    ) -> Sequence[IndexedMessage]:
        """UID-less rows in *folder* matching what a message says of itself.

        The sync engine asks this once per fetched message whose
        Message-ID matched nothing, so it has to be answerable from an
        index rather than by reading the folder.
        """
        ...

    def count_folder_messages(self, *, folder: FolderRef) -> int:
        """Return how many messages the folder holds."""
        ...

    def list_folder_messages(
        self, *, folder: FolderRef, limit: int | None = None
    ) -> Sequence[IndexedMessage]:
        """Return indexed messages from one folder, newest first.

        *limit* caps the result in SQL rather than leaving the caller to
        slice a whole folder it has already paid to build.
        """
        ...

    def list_folder_storage_keys(
        self, *, folder: FolderRef
    ) -> Mapping[str, MessageRef]:
        """Return ``{storage_key: message_ref}`` for every row in *folder*.

        Lean alternative to :meth:`list_folder_messages` for the
        local-mirror rescan, which only needs the storage_key set and a
        MessageRef per row.  Empty storage_keys (pending-append rows)
        are filtered out.
        """
        ...

    def list_folder_message_summaries(
        self,
        *,
        folder: FolderRef,
        active_only: bool = True,
        limit: int | None = None,
        offset: int = 0,
    ) -> Sequence[FolderMessageSummary]:
        """Return a narrow projection of messages in one folder for list display.

        Loads only the columns the folder list renders — no recipients,
        cc, body_text, base_flags, server_flags, extra_imap_flags,
        trashed_at or synced_at — and skips their parsing cost.
        ``active_only`` filters to ``local_status IN ('active',
        'pending_move')`` in SQL — pending-move rows are visible in
        their target folder while awaiting the next sync push.
        Ordered by ``received_at`` descending.

        *limit* and *offset* take one batch of that order
        (`pony.mail.views.ROW_BATCH` is what both front ends ask for), so a
        list can be drawn from the first batch while the rest is still
        coming.
        """
        ...

    def mark_folder_read(self, *, folder: FolderRef) -> int:
        """Add the SEEN flag to every active message in *folder* that lacks it.

        Returns the number of rows updated.  Implemented as a single SQL
        UPDATE so the caller doesn't have to materialise every message.
        """
        ...

    def adopt_uid(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        uid: int,
    ) -> bool:
        """Give an existing ``uid IS NULL`` row the handle its file has."""
        ...

    def search(
        self,
        *,
        query: SearchQuery,
        account_name: str | None,
        folder_name: str | None = None,
        limit: int = 500,
    ) -> Sequence[IndexedMessage]:
        """Run a metadata search query.

        *folder_name* narrows it; the narrowing belongs here rather than
        in a caller, because *limit* is applied before a caller could
        filter and the hits it wanted may all be past it.

        Selects every column, the message body among them.  A caller
        drawing a list of hits wants `search_message_summaries`
        instead.
        """
        ...

    def search_message_summaries(
        self,
        *,
        query: SearchQuery,
        account_name: str | None,
        folder_name: str | None = None,
        limit: int = 500,
    ) -> Sequence[FolderMessageSummary]:
        """Run the same search, narrowed to what a list of hits draws.

        What `list_folder_message_summaries` is to the folder list.  The
        body is the expensive column and no hit list shows it, so this
        is the path both front ends search through.
        """
        ...

    # ------------------------------------------------------------------
    # Folder sync state
    # ------------------------------------------------------------------

    def record_folder_sync_state(self, *, state: FolderSyncState) -> None:
        """Persist the sync watermark for one folder."""
        ...

    def get_folder_sync_state(
        self,
        *,
        account_name: str,
        folder_name: str,
    ) -> FolderSyncState | None:
        """Load the sync watermark for one folder, or None if never synced."""
        ...

    def list_folder_sync_states(
        self, *, account_name: str
    ) -> Sequence[FolderSyncState]:
        """Return all sync watermarks for one account."""
        ...

    # ------------------------------------------------------------------
    # UID / server-state queries (unified in the messages table)
    # ------------------------------------------------------------------

    def count_uids_for_folder(self, *, account_name: str, folder_name: str) -> int:
        """Return the number of rows with ``uid IS NOT NULL`` for one folder.

        Used by the sync fast-path to compare against the server's
        ``STATUS MESSAGES`` count.  Includes trashed rows whose delete has
        not yet been pushed — those still occupy a slot server-side.
        """
        ...

    def list_folder_uids(self, *, account_name: str, folder_name: str) -> set[int]:
        """Return the set of UIDs known locally for one folder.

        Used by the planner's fast-path UID-set check (compare against
        ``STATUS MESSAGES`` count) and by the slow-path UID diff.  Only
        rows with a non-NULL ``uid`` are included.
        """
        ...

    def list_folder_push_candidates(
        self, *, account_name: str, folder_name: str
    ) -> Sequence[PendingPush]:
        """Return rows needing a server-side push, SQL-filtered.

        A row qualifies when any of:

        - ``local_status='trashed'`` (pending delete / restore), or
        - ``local_status='active' AND uid IS NULL`` (pending append), or
        - ``local_status='pending_move'`` (move source recorded), or
        - ``local_status='active' AND uid IS NOT NULL AND
          local_flags != base_flags`` (flag drift).

        Quiescent folders return zero rows so the planner avoids
        hydrating 17k-row ``IndexedMessage``s to find no work.
        """
        ...

    def list_folder_slow_path_rows(
        self, *, account_name: str, folder_name: str
    ) -> Sequence[SlowPathRow]:
        """Return the narrow per-row projection the slow-path planner uses.

        ``_plan_folder`` only reads seven of nineteen columns, so
        hydrating full ``IndexedMessage`` rows for every message in the
        folder burns datetime parsing and flag-set construction on
        columns the planner never looks at.  This projection keeps the
        slow path linear in rows but drops the per-row constant.
        """
        ...

    def list_folder_slow_path_rows_by_uid(
        self,
        *,
        account_name: str,
        folder_name: str,
        uids: Sequence[int],
    ) -> Sequence[SlowPathRow]:
        """Return slow-path rows for a specific UID set."""
        ...

    def list_folder_base_flags(
        self, *, account_name: str, folder_name: str
    ) -> dict[int, tuple[frozenset[MessageFlag], frozenset[str]]]:
        """Return ``{uid: (base_flags, extra_imap_flags)}`` for UID-bearing rows.

        Used by the medium path to seed baseline flags for UIDs whose
        ``MODSEQ`` has not advanced — the server response only carries
        the changed UIDs, so the planner needs the cached baseline for
        the rest.  A two-column projection replaces a full-row hydration
        that was measured at 4-5s on a 100k-row mirror.
        """
        ...

    def remap_storage_keys(self, *, folder: FolderRef, remap: dict[str, str]) -> int:
        """Apply a mirror's ``{old_key: new_key}`` to a folder's rows.

        Compacting a mirror that numbers its messages by position
        renumbers them; this is how the index is told, rather than the
        numbering shifting underneath it.  Returns the rows changed.
        """
        ...

    def clear_uids_for_folder(self, *, account_name: str, folder_name: str) -> None:
        """NULL out uid, server_flags, extra_imap_flags, synced_at for a folder.

        Called when UIDVALIDITY changes and the UID epoch is invalid.
        """
        ...


class ImapClientSession(Protocol):
    """Interface for one authenticated IMAP session.

    Abstracts the wire protocol so the sync engine can be tested against
    a fake session without a real IMAP server.
    """

    def list_folders(self) -> Sequence[str]:
        """Return all mailbox names visible to this account."""
        ...

    def get_uid_validity(self, folder_name: str) -> int:
        """SELECT the folder and return its UIDVALIDITY.

        Always issues a SELECT so callers get a fresh value.  Subsequent
        fetch/store calls for the same folder reuse the selection without an
        extra round-trip; a different folder triggers a new SELECT.
        """
        ...

    def folder_quick_status(self, folder_name: str) -> FolderQuickStatus:
        """Return UIDVALIDITY / UIDNEXT / MESSAGES [/ HIGHESTMODSEQ] via STATUS.

        One cheap roundtrip that does **not** require a SELECT.  The sync
        planner uses this to short-circuit the full metadata scan on
        folders whose watermark and message count still match the local
        snapshot.  ``highest_modseq`` is ``None`` when the server does not
        advertise ``CONDSTORE``.
        """
        ...

    def fetch_uid_to_message_id(
        self, folder_name: str
    ) -> dict[int, tuple[str, FlagSet]]:
        """Return a mapping of UID → (Message-ID, flags) for all messages.

        An empty string is returned for messages that have no Message-ID
        header; the sync engine synthesises an ID in that case.
        """
        ...

    def fetch_flags(self, folder_name: str, uids: Sequence[int]) -> dict[int, FlagSet]:
        """Return a mapping of UID → (known_flags, extra_imap_flags)."""
        ...

    def fetch_flags_changed_since(
        self,
        folder_name: str,
        modseq: int,
    ) -> dict[int, FlagSet]:
        """Fetch flags for messages whose state changed since ``modseq``.

        Issues ``UID FETCH 1:* (FLAGS) (CHANGEDSINCE modseq)`` (RFC 7162
        CONDSTORE).  Returns only messages whose ``MODSEQ`` has advanced
        past the given value — typically a tiny subset of the folder.
        Callers must check for CONDSTORE support first (via
        :meth:`folder_quick_status` returning a non-None
        ``highest_modseq``) before using this method.
        """
        ...

    def fetch_message_bytes(self, folder_name: str, uid: int) -> bytes:
        """Fetch the full RFC 5322 message for one UID."""
        ...

    def fetch_messages_batch(
        self,
        folder_name: str,
        uids: Sequence[int],
    ) -> dict[int, bytes]:
        """Fetch full RFC 5322 messages for multiple UIDs."""
        ...

    def store_flags(
        self,
        folder_name: str,
        uid: int,
        flags: frozenset[MessageFlag],
        extra_imap_flags: frozenset[str] = frozenset(),
    ) -> None:
        """Replace the flag set for one message on the server.

        Uses an absolute STORE (not +FLAGS / -FLAGS) so replay is safe.
        *extra_imap_flags* are custom server flags that must be preserved.
        """
        ...

    def append_message(
        self,
        folder_name: str,
        raw_message: bytes,
        flags: frozenset[MessageFlag],
        extra_imap_flags: frozenset[str] = frozenset(),
    ) -> int | None:
        """Upload a message via IMAP APPEND.

        Returns the new UID assigned by the server when the response
        carries ``APPENDUID`` (RFC 4315 / UIDPLUS), otherwise ``None``.
        Callers without UIDPLUS support fall back to a UID SEARCH on
        the inserted Message-ID, or wait for the next sync to discover
        the UID.
        """
        ...

    def mark_deleted(self, folder_name: str, uid: int) -> None:
        """Set the \\Deleted flag on one message."""
        ...

    def expunge(
        self,
        folder_name: str,
        *,
        uids: Sequence[int] | None = None,
    ) -> None:
        """Expunge \\Deleted messages, limited to *uids* when given.

        An implementation that cannot scope the expunge (no UIDPLUS)
        may fall back to the whole folder, but must not pretend the
        request was scoped.
        """
        ...

    def move_message(
        self,
        source_folder: str,
        uid: int,
        target_folder: str,
    ) -> int | None:
        """Move one message from *source_folder* to *target_folder*.

        Uses IMAP ``UID MOVE`` (RFC 6851) when the server advertises
        the ``MOVE`` capability, otherwise falls back to ``UID COPY``
        + ``STORE +FLAGS \\Deleted`` + ``EXPUNGE`` on the source.

        Returns the new UID in *target_folder* when the server's
        response carries ``COPYUID``, otherwise ``None``.  Callers
        record the new UID on the local row to avoid re-emitting the
        move on the next sync.
        """
        ...

    def create_folder(self, folder_name: str) -> None:
        """Create a folder on the server (idempotent).

        Returns immediately when the folder already exists.  Used by the
        sync engine to propagate locally-created folders upstream.
        """
        ...

    def logout(self) -> None:
        """Close the session cleanly."""
        ...


class CredentialsProvider(Protocol):
    """Interface for resolving account passwords at runtime."""

    def get_password(self, *, account_name: str) -> str:
        """Return the password for the named account."""
        ...


class ContactRepository(Protocol):
    """Interface for the person-centric contacts store."""

    def connection(self) -> AbstractContextManager[None]:
        """Hold one transaction across a batch of operations.

        Same promise as :meth:`IndexRepository.connection`, and the same
        implementation behind it.  Importing an address book writes one
        record per contact, so a transaction is the difference between
        one commit and thousands.
        """
        ...

    def upsert_contact(self, *, contact: Contact) -> Contact:
        """Insert or update a contact record.  Returns the saved contact."""
        ...

    def find_contact_by_email(self, *, email_address: str) -> Contact | None:
        """Look up a contact by one of its email addresses."""
        ...

    def search_contacts(self, *, prefix: str, limit: int = 10) -> list[Contact]:
        """Search contacts by name, alias, or email address."""
        ...

    def get_contact(self, *, contact_id: int) -> Contact | None:
        """Look up one contact by its id, or None if it is gone."""
        ...

    def find_address_less_contact_by_name(
        self, *, first_name: str, last_name: str
    ) -> Contact | None:
        """An address-less contact with this (folded, trimmed) name."""
        ...

    def list_all_contacts(self) -> list[Contact]:
        """Return every contact record (for export)."""
        ...

    def delete_contact(self, *, contact_id: int) -> None:
        """Delete a contact and its emails/aliases."""
        ...

    def merge_contacts(self, *, target_id: int, source_ids: list[int]) -> Contact:
        """Merge *source_ids* into *target_id*.

        Emails and aliases from the sources are added to the target.
        Message counts are summed.  Source records are deleted.
        Returns the merged contact.
        """
        ...

    def harvest_contacts(self, messages: Iterable[IndexedMessage]) -> None:
        """Extract addresses from *messages* and upsert them into the store."""
        ...


type ImapSessionFactory = Callable[[AccountConfig, str], ImapClientSession]
