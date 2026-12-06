"""Local mirror storage backends."""

from __future__ import annotations

import array
import concurrent.futures
import contextlib
import itertools
import mailbox
import mmap
import os
import re
import struct
import sys
import time
import weakref
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from pathlib import Path

from .domain import FolderRef, MessageFlag
from .protocols import MirrorRepository

# How many mirror writes may be in flight before a caller has to wait.
# The queue holds message bodies, so this is a memory bound, not a
# throughput knob: four writer threads are never short of work at this
# depth, and a folder of any size costs the same resident memory.
_MAX_PENDING_WRITES = 32

# How much of a message to move per read when rewriting an mbox.  The
# stdlib's own rewrite uses 4096 bytes, which is a syscall pair per page
# and measures 534 MB/s on a file the disk itself reads at 1250 MB/s.
_COPY_CHUNK = 1 << 20

# ---------------------------------------------------------------------------
# Maildir backend
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _WriteQueue:
    """The async writes one Maildir mirror has in flight.

    Kept apart from the repository so that the finalizer which drains it
    holds no reference back to one.  That is what the mbox backend does
    with its open handles, for the same two reasons: a ``__del__`` that
    reaches for attributes an interrupted ``__init__`` never assigned
    raises again while the object is being collected, and an
    ``atexit.register(self._shutdown)`` keeps every repository ever
    built alive until the process ends.
    """

    pool: concurrent.futures.ThreadPoolExecutor | None = None
    futures: list[concurrent.futures.Future[int]] = field(default_factory=list)
    #: A write that failed while the queue was being drained to make
    #: room, kept until `flush_writes` can raise it.  Raising it from
    #: `_drain_pending` blamed whichever message happened to be being
    #: stored at the time, which is never the one that failed.
    failure: BaseException | None = None


def _finish_writes(writes: _WriteQueue) -> None:
    """Wait for every queued write, raising the first failure.

    A failure noticed earlier, while the queue was being drained to
    make room for another write, is raised here too: this is the call
    whose contract is "every write is on disk, or you are told".
    """
    futures, writes.futures = writes.futures, []
    earlier, writes.failure = writes.failure, None
    if futures:
        done, _ = concurrent.futures.wait(futures)
        for future in done:
            if earlier is None:
                earlier = future.exception()
    if earlier is not None:
        raise earlier


def _release_writes(writes: _WriteQueue) -> None:
    """Drain *writes* and give the pool back, whatever happened.

    The exit path, so it reports nothing and raises nothing: a write
    that failed is the business of whoever called ``flush_writes``, and
    at collection time there is nobody left to tell.
    """
    with contextlib.suppress(Exception):
        _finish_writes(writes)
    if writes.pool is not None:
        writes.pool.shutdown(wait=True)
        writes.pool = None


#: The three directories a Maildir is made of.
_MAILDIR_SUBDIRS = ("cur", "new", "tmp")


def _make_maildir(path: Path) -> Path:
    """*path* as a Maildir: the directory and its three subdirectories.

    The loop was written out three times, and the third copy opened a
    folder's directories without touching the ``_ensured_dirs`` cache
    the other two maintain -- so a folder could be created twice over
    and the cache still say it had not been.
    """
    for subdir in _MAILDIR_SUBDIRS:
        (path / subdir).mkdir(parents=True, exist_ok=True)
    return path


class _SingleAccountMirror:
    """The part of a mirror repository that is about one account.

    Each backend mirrors exactly one account, and each answered "is this
    my account?" with the same two methods, byte for byte.  The check is
    on every entry point because a mirror that accepted another
    account's folder would write one account's mail into another's
    directory.
    """

    _account_name: str

    def _require_account(self, account_name: str) -> None:
        if account_name != self._account_name:
            raise ValueError(f"unknown account: {account_name}")

    def _require_folder(self, folder: FolderRef) -> None:
        self._require_account(folder.account_name)


class MaildirMirrorRepository(_SingleAccountMirror, MirrorRepository):
    """Maildir-backed mirror repository."""

    #: A filename can hold `,V=<uidvalidity>,U=<uid>`, so it does.
    carries_handles = True

    def __init__(self, *, account_name: str, root_dir: Path) -> None:
        self._account_name = account_name
        self._root_dir = root_dir
        self._ensured_dirs: set[str] = set()
        self._sequence = itertools.count()
        self._writes = _WriteQueue()
        # Before the first thing that can fail, so an object that never
        # finished being built is still one the finalizer can run on.
        self._finalizer = weakref.finalize(self, _release_writes, self._writes)
        _make_maildir(self._root_dir)

    def list_folders(self, *, account_name: str) -> tuple[FolderRef, ...]:
        self._require_account(account_name)
        folder_names = ["INBOX"]
        for candidate in sorted(self._root_dir.glob(".*")):
            if not candidate.is_dir():
                continue
            name = candidate.name[1:]
            if not name:
                continue
            # The on-disk name is already sanitized; use it as-is.
            # For IMAP accounts the server provides the real folder names.
            folder_names.append(name)
        return tuple(
            FolderRef(account_name=self._account_name, folder_name=name)
            for name in folder_names
        )

    def _ensure_folder_dirs(self, folder_name: str) -> Path:
        """Create Maildir subdirs for *folder_name* (cached)."""
        if folder_name in self._ensured_dirs:
            return self._maildir_folder_path(folder_name)
        folder_path = _make_maildir(self._maildir_folder_path(folder_name))
        self._ensured_dirs.add(folder_name)
        return folder_path

    def _make_filename(self, *, uid: int | None, uid_validity: int) -> str:
        """Generate a Maildir filename, carrying the server handle if known.

        ``{time}.{counter}.{pid}`` is the unique part.  The counter is
        what makes it unique: two calls can land in the same microsecond,
        and the pid is constant within a process, so the timestamp alone
        collided and one write silently overwrote the other.  The pid
        still separates two Pony processes (a TUI and a browser server)
        that start inside the same microsecond.

        ``,V=<uidvalidity>,U=<uid>`` is appended once the server handle
        is known -- the mbsync/Dovecot convention, legal on NTFS, APFS
        and ext4.  It makes the mirror self-describing: the index can be
        rebuilt from it offline, a re-download of the same UID writes
        the same name instead of a duplicate, and *absence* of ``,U=``
        means the message exists only here and has yet to be APPENDed.
        """
        name = f"{time.time():.6f}.{next(self._sequence)}.{os.getpid()}"
        if uid is None:
            return name
        return f"{name},V={uid_validity},U={uid}"

    def store_message(
        self,
        *,
        folder: FolderRef,
        raw_message: bytes,
        uid: int | None = None,
        uid_validity: int = 0,
    ) -> str:
        self._require_folder(folder)
        folder_path = self._ensure_folder_dirs(folder.folder_name)
        filename = self._make_filename(uid=uid, uid_validity=uid_validity)
        new_path = folder_path / "new" / filename
        new_path.write_bytes(raw_message)
        return filename

    def store_message_async(
        self,
        *,
        folder: FolderRef,
        raw_message: bytes,
        uid: int | None = None,
        uid_validity: int = 0,
    ) -> str:
        """Generate the filename and return immediately; write in background.

        The actual ``write_bytes`` is submitted to a thread pool.  Call
        :meth:`flush_writes` to wait for all pending writes to complete.
        """
        self._require_folder(folder)
        folder_path = self._ensure_folder_dirs(folder.folder_name)
        filename = self._make_filename(uid=uid, uid_validity=uid_validity)
        new_path = folder_path / "new" / filename
        if self._writes.pool is None:
            self._writes.pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=4,
                thread_name_prefix="mirror-write",
            )
        future = self._writes.pool.submit(new_path.write_bytes, raw_message)
        self._writes.futures.append(future)
        # A submitted task holds its message body until a worker runs it,
        # and the executor's queue is unbounded: a caller that stores
        # faster than four threads can write would otherwise pile a whole
        # folder's mail into memory.  Waiting here is what keeps the cost
        # of a 50,000-message folder the same as a 50-message one.
        if len(self._writes.futures) >= _MAX_PENDING_WRITES:
            self._drain_pending(keep=_MAX_PENDING_WRITES // 2)
        return filename

    def _drain_pending(self, *, keep: int) -> None:
        """Wait, oldest first, until at most *keep* writes are in flight.

        A failure is kept rather than raised: this runs inside
        ``store_message_async``, so raising it here reported the failure
        against the message being stored now instead of the one that
        actually failed.  ``flush_writes`` is where a caller asks
        whether the writes landed, and it is where it is told.
        """
        while len(self._writes.futures) > keep:
            failed = self._writes.futures.pop(0).exception()
            if failed is not None and self._writes.failure is None:
                self._writes.failure = failed

    def flush_writes(self) -> None:
        """Wait for all pending async writes to complete.

        Raises the first exception encountered, if any.
        """
        _finish_writes(self._writes)

    def _shutdown(self) -> None:
        """Wait for pending writes and release the thread pool.

        The same thing the finalizer does at collection or at process
        exit; a caller that knows it is finished with the mirror can say
        so earlier.
        """
        _release_writes(self._writes)

    def list_messages(self, *, folder: FolderRef) -> tuple[str, ...]:
        self._require_folder(folder)
        maildir = self._open_maildir(folder_name=folder.folder_name)
        return self.storage_order(str(key) for key in maildir.keys())  # noqa: SIM118

    def storage_order(self, keys: Iterable[str]) -> tuple[str, ...]:
        # A Maildir key is a filename, and one file's name says nothing
        # about where the next one sits, so there is no layout order to
        # recover.  Text order at least makes the caller deterministic.
        return tuple(sorted(keys))

    def get_message_bytes(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        message_id: str = "",  # noqa: ARG002
    ) -> bytes:
        self._require_folder(folder)
        path = self._find_message_file(
            folder_name=folder.folder_name,
            storage_key=storage_key,
        )
        if path is None:
            raise KeyError(f"message not found: {storage_key}")
        return path.read_bytes()

    def _find_message_file(
        self,
        *,
        folder_name: str,
        storage_key: str,
    ) -> Path | None:
        """Locate the Maildir file for a storage_key (handles flag suffixes).

        Uses glob instead of a full directory scan so lookup is fast even
        in folders with thousands of messages.
        """
        folder_path = self._maildir_folder_path(folder_name)
        for subdir in ("cur", "new"):
            d = folder_path / subdir
            if not d.exists():
                continue
            # Exact match first (no flag suffix).
            exact = d / storage_key
            if exact.exists():
                return exact
        # Suffix fallback: escape glob meta-characters only when needed.
        escaped = _glob_escape(storage_key)
        for subdir in ("cur", "new"):
            d = folder_path / subdir
            if not d.exists():
                continue
            for pattern in (f"{escaped}!*", f"{escaped}:*"):
                matches = list(d.glob(pattern))
                if matches:
                    return matches[0]
        return None

    def stamp_uid(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        uid: int,
        uid_validity: int,
    ) -> str:
        """Rename the file to carry *uid*, returning the new storage_key.

        A message composed here is stored before the server has given it
        a UID; APPEND supplies one afterwards (RFC 4315 APPENDUID), and
        this is what records it on disk.  Returns *storage_key*
        unchanged when the file is missing or already carries a handle.
        """
        self._require_folder(folder)
        if uid_of(storage_key) is not None:
            return storage_key
        current = self._find_message_file(
            folder_name=folder.folder_name,
            storage_key=storage_key,
        )
        if current is None:
            return storage_key
        suffix = current.name[len(storage_key) :]
        new_key = f"{storage_key},V={uid_validity},U={uid}"
        current.rename(current.with_name(new_key + suffix))
        return new_key

    def compact_folder(self, *, folder: FolderRef) -> dict[str, str]:
        """Nothing to reclaim: a Maildir delete removes the file at once."""
        self._require_folder(folder)
        return {}

    def set_flags(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        flags: frozenset[MessageFlag],
    ) -> None:
        self._require_folder(folder)
        path = self._find_message_file(
            folder_name=folder.folder_name,
            storage_key=storage_key,
        )
        if path is None:
            raise KeyError(f"message not found: {storage_key}")
        # Rename the file with Maildir flag suffix in cur/.
        flag_str = _maildir_flags(flags)
        folder_path = self._maildir_folder_path(folder.folder_name)
        cur_dir = folder_path / "cur"
        cur_dir.mkdir(parents=True, exist_ok=True)
        new_name = f"{storage_key}!2,{flag_str}"
        dest = cur_dir / new_name
        path.rename(dest)

    def delete_message(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
    ) -> None:
        self._require_folder(folder)
        path = self._find_message_file(
            folder_name=folder.folder_name,
            storage_key=storage_key,
        )
        if path is not None:
            path.unlink(missing_ok=True)

    def move_message_to_folder(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        target_folder: str,
    ) -> str:
        """Rename the Maildir file into *target_folder*'s directory.

        The filename (and therefore the storage_key) is preserved —
        Maildir filenames are globally unique, so the returned key still
        identifies the same physical message.
        """
        self._require_folder(folder)
        if target_folder == folder.folder_name:
            return storage_key
        src = self._find_message_file(
            folder_name=folder.folder_name,
            storage_key=storage_key,
        )
        if src is None:
            raise KeyError(f"message not found: {storage_key}")
        self._ensure_folder_dirs(target_folder)
        target_path = self._maildir_folder_path(target_folder)
        subdir = src.parent.name  # "cur" or "new"
        dest_dir = target_path / subdir
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        src.rename(dest)
        return storage_key

    def create_folder(self, *, account_name: str, folder_name: str) -> None:
        """Create an empty Maildir-backed folder (idempotent)."""
        self._require_account(account_name)
        self._ensure_folder_dirs(folder_name)

    def folder_mtime_ns(self, *, folder: FolderRef) -> int:
        """Max mtime across ``cur/`` and ``new/`` — the directories that
        receive file renames when mail is delivered or classified."""
        self._require_folder(folder)
        folder_path = self._maildir_folder_path(folder.folder_name)
        latest = 0
        for subdir in ("cur", "new"):
            path = folder_path / subdir
            try:
                mtime = path.stat().st_mtime_ns
            except (FileNotFoundError, OSError):
                continue
            if mtime > latest:
                latest = mtime
        return latest

    def _open_maildir(self, *, folder_name: str) -> mailbox.Maildir:
        if folder_name == "INBOX":
            maildir = mailbox.Maildir(self._root_dir, create=True)
            maildir.colon = "!"
            return maildir

        folder_path = self._ensure_folder_dirs(folder_name)
        maildir = mailbox.Maildir(folder_path, create=True)
        maildir.colon = "!"
        return maildir

    def _maildir_folder_path(self, folder_name: str) -> Path:
        if folder_name == "INBOX":
            return self._root_dir
        encoded = _sanitize_for_path(folder_name)
        return self._root_dir / f".{encoded}"


# ---------------------------------------------------------------------------
# mbox backend
# ---------------------------------------------------------------------------


def _mbox_key_rank(storage_key: str) -> tuple[int, int, str]:
    """Sort key putting mbox positions in file order.

    A key that is not a decimal position names no position, so it sorts
    after every key that does, by text.  Changing an account's
    ``mirror.format`` leaves the other backend's keys in the index, and
    those rows reach here on their way to being pruned: ordering them is
    not worth raising over.
    """
    try:
        return (0, int(storage_key), "")
    except ValueError:
        return (1, 0, storage_key)


def _mbox_has_pending_writes(open_handles: dict[str, mailbox.mbox]) -> bool:
    """Whether any handle holds a change its file does not have yet.

    ``_pending`` is set by modifying a message, which makes the next
    flush rewrite the file; ``_pending_sync`` is set by appending one,
    which makes it ``fsync``.  Either is work that would be lost.
    Reading a folder sets neither, which is the whole point of asking.
    """
    return any(
        mbox._pending or mbox._pending_sync  # type: ignore[attr-defined]  # noqa: SLF001
        for mbox in open_handles.values()
    )


def _close_mbox_handles(open_handles: dict[str, mailbox.mbox]) -> None:
    """Flush cached handles without retaining their repository."""
    # Only when there is something to lose.  This ran for any open
    # handle, so merely *reading* a folder and quitting printed "do not
    # interrupt" over a flush that had nothing to write -- which teaches
    # a reader to ignore the one case where it matters.
    if _mbox_has_pending_writes(open_handles):
        print(
            "Flushing mail storage — do not interrupt…",
            file=sys.stderr,
            flush=True,
        )
    for folder_name, mbox in open_handles.items():
        try:
            mbox.flush()
            mbox.close()
        except Exception as exc:  # noqa: BLE001
            print(
                f"Warning: could not flush {folder_name}: {exc}",
                file=sys.stderr,
                flush=True,
            )
    open_handles.clear()


class MboxMirrorRepository(_SingleAccountMirror, MirrorRepository):
    """mbox-backed mirror repository.

    mbox files are cached while a batch is active. Parsing the table of
    contents on every operation is O(file size) and would make bulk access
    quadratic. ``flush_writes`` closes the cached handles so Windows permits
    another process to atomically replace the file; a finalizer is the safety
    net for callers that omit that batch boundary.

    mbox is not crash-safe: a hard kill before a flush can leave the file in
    an inconsistent state.  Prefer Maildir for accounts where durability
    matters.
    """

    #: An mbox key is a position in a file; nothing in it can carry a
    #: handle, which is what makes `stamp_uid` a no-op here.
    carries_handles = False

    def __init__(self, *, account_name: str, root_dir: Path) -> None:
        self._account_name = account_name
        self._root_dir = root_dir
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._open_handles: dict[str, mailbox.mbox] = {}
        # Keys whose message is marked deleted but still in the
        # file, per folder.  Populated with the table of contents.
        self._deleted_keys: dict[str, set[int]] = {}
        self._finalizer = weakref.finalize(
            self,
            _close_mbox_handles,
            self._open_handles,
        )

    def list_folders(self, *, account_name: str) -> tuple[FolderRef, ...]:
        self._require_account(account_name)
        folder_names: list[str] = []
        for candidate in sorted(self._root_dir.glob("*.mbox")):
            folder_names.append(_decode_folder_name(candidate.stem))
        if "INBOX" not in folder_names:
            folder_names.insert(0, "INBOX")
        return tuple(
            FolderRef(account_name=self._account_name, folder_name=name)
            for name in sorted(set(folder_names))
        )

    def store_message(
        self,
        *,
        folder: FolderRef,
        raw_message: bytes,
        uid: int | None = None,  # noqa: ARG002
        uid_validity: int = 0,  # noqa: ARG002
    ) -> str:
        """Store a message.  An mbox key is a position, so no UID fits.

        Local accounts are the mbox users and sync skips them, so they
        never have a server handle to record.
        """
        self._require_folder(folder)
        parsed = BytesParser(policy=policy.default).parsebytes(raw_message)
        message = mailbox.mboxMessage(parsed)
        with self._locked(folder.folder_name) as mbox:
            key = str(mbox.add(message))
            mbox.flush()
        return key

    def store_message_async(
        self,
        *,
        folder: FolderRef,
        raw_message: bytes,
        uid: int | None = None,
        uid_validity: int = 0,
    ) -> str:
        """Store synchronously — an mbox key is the message's position.

        There is nothing to defer: the key only exists once the message
        has been appended, so there is no way to hand one back early.
        """
        return self.store_message(
            folder=folder,
            raw_message=raw_message,
            uid=uid,
            uid_validity=uid_validity,
        )

    def list_messages(self, *, folder: FolderRef) -> tuple[str, ...]:
        self._require_folder(folder)
        mbox = self._open_mbox(folder_name=folder.folder_name)
        # mbox.keys() calls iteritems() which calls get_message() for every
        # entry.  get_message() decodes the "From " envelope line as ASCII and
        # raises UnicodeDecodeError on non-ASCII mail.  _toc maps int keys to
        # byte-offset pairs; read it directly to avoid per-message I/O.
        # _toc is None until _generate_toc() is called (it's lazy — triggered
        # by _lookup() on first message access).  Force it here so empty
        # mailboxes return [] rather than crashing.
        if mbox._toc is None:  # type: ignore[attr-defined]
            mbox._generate_toc()  # type: ignore[attr-defined]
        deleted = self._deleted_keys.get(folder.folder_name, set())
        return self.storage_order(
            str(k)
            for k in mbox._toc  # type: ignore[attr-defined]
            if k not in deleted
        )

    def storage_order(self, keys: Iterable[str]) -> tuple[str, ...]:
        # An mbox key is a position in the file, so ascending position is
        # ascending byte offset and a caller reading a whole folder makes
        # one forward pass instead of seeking per message.
        return tuple(sorted(keys, key=_mbox_key_rank))

    def get_message_bytes(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        message_id: str = "",
    ) -> bytes:
        self._require_folder(folder)
        # Fast path: if a Message-ID is provided and the mbox is not already
        # open (no cached TOC), search directly via mmap to avoid a full scan.
        if message_id and folder.folder_name not in self._open_handles:
            path = self._folder_file(folder.folder_name)
            result = _mbox_find_message_by_id(path, message_id)
            if result is not None:
                return result
        mbox = self._open_mbox(folder_name=folder.folder_name)
        key = int(storage_key)
        self._require_not_deleted(folder.folder_name, key, storage_key)
        return _mbox_get_bytes(mbox, key, storage_key)

    def set_flags(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        flags: frozenset[MessageFlag],
    ) -> None:
        self._require_folder(folder)
        key = int(storage_key)
        with self._locked(folder.folder_name) as mbox:
            self._require_not_deleted(folder.folder_name, key, storage_key)
            updated = mailbox.mboxMessage(_mbox_get_message(mbox, key, storage_key))
            _set_mbox_flags(updated, flags=flags)
            mbox[key] = updated  # type: ignore[index]  # typeshed: str; runtime: int
            mbox.flush()

    def delete_message(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
    ) -> None:
        self._require_folder(folder)
        key = int(storage_key)
        # Mark the message deleted instead of removing it.  A storage_key
        # here is the message's ordinal position, and removing a message
        # renumbers every message after it — silently, on the next open,
        # long after the index recorded the old numbers.  Appends and
        # flag writes both leave the numbering alone; only removal moves
        # it.  So the file is append-only and deletion is a mark, which
        # makes the ordinals durable keys.  ``compact_folder`` reclaims
        # the space and reports how the keys moved.
        with self._locked(folder.folder_name) as mbox:
            message = mailbox.mboxMessage(_mbox_get_message(mbox, key, storage_key))
            message.add_flag("D")
            mbox[key] = message  # type: ignore[index]  # typeshed: str; runtime: int
            self._deleted_keys.setdefault(folder.folder_name, set()).add(key)
        # Flush is deferred: call flush_writes() to commit pending marks.
        # The weakref.finalize() set up in __init__ also flushes every
        # open handle when this repository is collected or the process
        # exits.

    def stamp_uid(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        uid: int,  # noqa: ARG002
        uid_validity: int,  # noqa: ARG002
    ) -> str:
        """No-op: an mbox key is a position and cannot carry a handle."""
        self._require_folder(folder)
        return storage_key

    def compact_folder(self, *, folder: FolderRef) -> dict[str, str]:
        """Drop deleted messages from the file and report how keys moved.

        This is the only operation that renumbers, and it is the reason
        deletion does not: the caller gets ``{old_key: new_key}`` back
        and can update the index in the same transaction, instead of the
        numbering shifting silently under rows that were written long
        ago.  Keys absent from the mapping were the deleted ones.

        Returns an empty mapping when there is nothing to reclaim, so a
        caller can compact unconditionally and pay only a scan.
        """
        self._require_folder(folder)
        folder_name = folder.folder_name
        with self._locked(folder_name) as mbox:
            deleted = set(self._deleted_keys.get(folder_name, set()))
            if not deleted:
                return {}
            # Pending marks have to reach the file before it is read.
            # Deletion defers its flush, so without this the rewrite
            # copies from a file that still holds the messages the
            # tombstones name, and the offsets it copies by are the ones
            # from before the marks were applied.
            mbox.flush()
            # Taken after the flush and before the handle goes: this is
            # the picture the rewrite reads, and the rewrite replaces the
            # file underneath the handle that holds it.
            toc: dict[int, tuple[int, int]] = dict(mbox._toc or {})  # type: ignore[attr-defined]
        survivors = [key for key in sorted(toc) if key not in deleted]

        path = self._folder_file(folder_name)
        self._close_handle(folder_name)
        new_toc = _rewrite_without(path, toc=toc, survivors=survivors)
        with contextlib.suppress(OSError):
            stat = path.stat()
            _write_toc_cache(
                self._toc_cache_file_for(path),
                toc=new_toc,
                deleted=set(),
                file_size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
            )
        # The new key is the message's position in the rewritten file,
        # which is its index among the survivors — not what ``add``
        # returns.  ``add`` continues the counter of the handle it was
        # called on, and those numbers do not survive the next open,
        # which is exactly the trap this whole design exists to avoid.
        return {str(old): str(new) for new, old in enumerate(survivors)}

    def _discard_handle(self, folder_name: str) -> None:
        """Drop a cached handle without writing anything back."""
        mbox = self._open_handles.pop(folder_name, None)
        self._deleted_keys.pop(folder_name, None)
        if mbox is not None:
            with contextlib.suppress(Exception):
                mbox.unlock()
            with contextlib.suppress(Exception):
                mbox.close()

    def _close_handle(self, folder_name: str) -> None:
        """Flush and forget the cached handle for *folder_name*."""
        mbox = self._open_handles.pop(folder_name, None)
        self._deleted_keys.pop(folder_name, None)
        if mbox is not None:
            mbox.flush()
            mbox.close()

    def _require_not_deleted(
        self, folder_name: str, key: int, storage_key: str
    ) -> None:
        """Raise if *key* names a message that has been deleted.

        A tombstoned message is still in the file so that the ordinals
        after it do not move, but it must behave as absent to everyone
        above this layer.
        """
        if key in self._deleted_keys.get(folder_name, set()):
            raise KeyError(f"message not found: {storage_key}")

    def flush_writes(self) -> None:
        """Flush pending mbox changes and release their file handles.

        Called by the sync engine after it finishes processing a folder so
        that N deletions trigger a single file rewrite rather than N. Closing
        here is also required on Windows, where another repository cannot
        replace an mbox file while this repository still has it open.
        """
        for folder_name in list(self._open_handles):
            with self._locked(folder_name) as mbox:
                mbox.flush()
                # The one moment the handle's table and the file agree.
                self._save_toc_cache(folder_name, mbox)
            self._close_handle(folder_name)

    def move_message_to_folder(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        target_folder: str,
    ) -> str:
        """Copy the message into *target_folder*'s mbox and remove from source.

        mbox keys are per-file, so the returned storage_key is new.
        """
        self._require_folder(folder)
        if target_folder == folder.folder_name:
            return storage_key
        key = int(storage_key)
        # Three short critical sections rather than one holding both
        # mailboxes: a second instance moving the other way would
        # deadlock against a nested pair.
        with self._locked(folder.folder_name) as src:
            self._require_not_deleted(folder.folder_name, key, storage_key)
            message = _mbox_get_message(src, key, storage_key)
        with self._locked(target_folder) as dest:
            new_key = str(dest.add(mailbox.mboxMessage(message)))
            dest.flush()
        # Tombstone rather than remove, for the same reason deletion
        # does: removing renumbers every key after it in the source.
        with self._locked(folder.folder_name) as src:
            marked = mailbox.mboxMessage(_mbox_get_message(src, key, storage_key))
            marked.add_flag("D")
            src[key] = marked  # type: ignore[index]  # typeshed: str; runtime: int
            self._deleted_keys.setdefault(folder.folder_name, set()).add(key)
        # The source flush is deferred, exactly as `delete_message`
        # defers its own and for the same reason: setting an item makes
        # the next flush rewrite the whole file, so flushing here costs
        # one full rewrite of the source *per message moved*.  On an
        # archive folder of three gigabytes that is 5.6 s each, and
        # deleting fifty marked messages took four and a half minutes.
        # `mailbox_ops.flush_mirror` commits the batch instead.
        return new_key

    def create_folder(self, *, account_name: str, folder_name: str) -> None:
        """Create an empty mbox-backed folder (idempotent)."""
        self._require_account(account_name)
        # _open_mbox opens the file with create=True; flush materialises
        # an empty file on disk even with no messages added.
        with self._locked(folder_name) as mbox:
            mbox.flush()

    def folder_mtime_ns(self, *, folder: FolderRef) -> int:
        """mbox files are a single flat file per folder — stat it."""
        self._require_folder(folder)
        path = self._folder_file(folder.folder_name)
        try:
            return path.stat().st_mtime_ns
        except (FileNotFoundError, OSError):
            return 0

    @contextlib.contextmanager
    def _locked(self, folder_name: str) -> Iterator[mailbox.mbox]:
        """Hold the mailbox lock for one mutation, over a fresh view.

        Two things are needed and neither is sufficient alone.

        The lock — a dotlock plus flock, which is what every other mbox
        reader honours — keeps a second writer out for the duration.
        Without it two Pony instances interleave their rewrites and one
        silently loses the other's mail.

        Revalidation is the other half.  A handle caches the table of
        contents, so a writer that has been idle holds a picture of the
        file from before the other instance appended to it — and a flush
        rewrites the file from that picture, dropping whatever it does
        not know about.  Taking the lock is therefore the moment to
        check whether the file moved underneath us and re-read it if so.
        """
        mbox = self._open_mbox(folder_name=folder_name)
        mbox.lock()
        try:
            if self._file_changed_underneath(folder_name, mbox):
                # Discarded, never flushed.  Flushing rewrites the file
                # from the stale table of contents, which is exactly the
                # loss this is here to prevent — the handle's picture of
                # the file predates whatever the other writer appended.
                self._discard_handle(folder_name)
                mbox = self._open_mbox(folder_name=folder_name)
                mbox.lock()
            yield mbox
        finally:
            with contextlib.suppress(Exception):
                mbox.unlock()

    def _file_changed_underneath(self, folder_name: str, mbox: mailbox.mbox) -> bool:
        """Has the file grown or shrunk since this handle read it?"""
        try:
            size = self._folder_file(folder_name).stat().st_size
        except OSError:
            return False
        return bool(size != mbox._file_length)  # type: ignore[attr-defined]

    def _open_mbox(self, *, folder_name: str) -> mailbox.mbox:
        # mailbox.mbox uses int keys at runtime; typeshed stubs incorrectly
        # declare str keys inherited from the Mailbox base class.  Call sites
        # that pass int keys carry a targeted type: ignore comment.
        if folder_name not in self._open_handles:
            path = self._folder_file(folder_name)
            mbox = mailbox.mbox(path, create=True)
            # Pre-populate the TOC rather than leaving stdlib's lazy
            # ``_generate_toc`` to do it (readline + tell per line).
            toc, next_key, file_length, deleted = self._load_toc(path)
            mbox._toc = toc  # type: ignore[attr-defined]
            mbox._next_key = next_key  # type: ignore[attr-defined]
            mbox._file_length = file_length  # type: ignore[attr-defined]
            self._open_handles[folder_name] = mbox
            self._deleted_keys[folder_name] = deleted
        return self._open_handles[folder_name]

    def _load_toc(
        self, path: Path
    ) -> tuple[dict[int, tuple[int, int]], int, int, set[int]]:
        """*path*'s table of contents, from its sidecar when that still fits.

        Falls back to the scan for a sidecar that is missing, stale or
        unreadable, and refreshes it from the result -- so a cold mirror
        pays one rebuild per folder and then stops paying.
        """
        cache_file = self._toc_cache_file_for(path)
        try:
            stat = path.stat()
        except OSError:
            return _build_mbox_toc(path)
        cached = _read_toc_cache(
            cache_file, file_size=stat.st_size, mtime_ns=stat.st_mtime_ns
        )
        if cached is not None:
            toc, deleted = cached
            return toc, len(toc), stat.st_size, deleted
        toc, next_key, file_length, deleted = _build_mbox_toc(path)
        # Stamped from a stat taken *after* the scan: a file that changed
        # while it was being read must not be described by this cache.
        with contextlib.suppress(OSError):
            fresh = path.stat()
            _write_toc_cache(
                cache_file,
                toc=toc,
                deleted=deleted,
                file_size=fresh.st_size,
                mtime_ns=fresh.st_mtime_ns,
            )
        return toc, next_key, file_length, deleted

    def _save_toc_cache(self, folder_name: str, mbox: mailbox.mbox) -> None:
        """Refresh *folder_name*'s sidecar from a table just made valid.

        Called at a flush, where the handle's table and the file on disk
        have just been brought back into agreement.  Anywhere else they
        may disagree, and the stamp is what keeps that from mattering:
        an unrefreshed sidecar describes the file as it was and is
        rejected on the next open.
        """
        path = self._folder_file(folder_name)
        with contextlib.suppress(OSError):
            stat = path.stat()
            _write_toc_cache(
                self._toc_cache_file_for(path),
                toc=mbox._toc or {},  # type: ignore[attr-defined]
                deleted=self._deleted_keys.get(folder_name, set()),
                file_size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
            )

    @staticmethod
    def _toc_cache_file_for(path: Path) -> Path:
        return path.with_name(f"{path.name}{_TOC_CACHE_SUFFIX}")

    def _folder_file(self, folder_name: str) -> Path:
        encoded = encode_folder_name(folder_name)
        return self._root_dir / f"{encoded}.mbox"


# ---------------------------------------------------------------------------
# mbox helpers
# ---------------------------------------------------------------------------


# Line separator used by ``mailbox.mbox`` when deciding whether the line
# preceding a "From " envelope counts as "blank" — this controls the
# trailing-linesep trim in the per-message stop offset.  The stdlib uses
# ``os.linesep``; matching it keeps our TOC byte-identical to
# ``_generate_toc`` output.
_MBOX_LINESEP = os.linesep.encode("ascii")


def _build_mbox_toc(
    path: Path,
) -> tuple[dict[int, tuple[int, int]], int, int, set[int]]:
    """Build an mbox TOC by mmap + bytes-scanning for ``From `` separators.

    Returns ``(toc, next_key, file_length, tombstoned_keys)``.  The first
    three match the semantics of ``mailbox.mbox._generate_toc`` so they
    can be assigned to ``mbox._toc`` / ``mbox._next_key`` /
    ``mbox._file_length`` directly; the fourth reports which keys hold a
    message that has been deleted but not yet compacted away.

    The stdlib implementation calls ``readline`` + ``tell`` on a buffered
    file object once per line, which on a multi-GB mbox dominates the
    cost (the ``tell`` syscall alone accounted for ~40 % of the time in
    a Pilot-driven profile of Old/Archives-2015).  Here we do a single
    C-level ``mmap.find`` pass for ``\\nFrom `` boundaries and resolve
    line lengths and ``last_was_empty`` from raw byte slices.
    """
    size = path.stat().st_size
    if size == 0:
        return {}, 0, 0, set()

    linesep = _MBOX_LINESEP
    linesep_len = len(linesep)
    double_linesep = linesep + linesep
    double_len = 2 * linesep_len

    with open(path, "rb") as fh:
        mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
    try:
        from_positions: list[int] = []
        if size >= 5 and mm[0:5] == b"From ":
            from_positions.append(0)
        cursor = 0
        while True:
            j = mm.find(b"\nFrom ", cursor)
            if j < 0:
                break
            from_positions.append(j + 1)
            cursor = j + 1

        starts: list[int] = []
        stops: list[int] = []
        for idx, pos in enumerate(from_positions):
            if idx > 0:
                # ``last_was_empty`` is True iff the line immediately
                # preceding this "From " line was exactly ``linesep``.
                # That requires the previous-previous line to also have
                # ended with linesep — i.e. bytes [pos - 2L : pos] are
                # ``linesep + linesep``.
                if pos >= double_len and mm[pos - double_len : pos] == double_linesep:
                    stops.append(pos - linesep_len)
                else:
                    stops.append(pos)
            # ``starts`` points AT the "From " envelope line, matching
            # ``mailbox.mbox._generate_toc`` (``mbox.get_file(key,
            # from_=False)`` skips the line internally).
            starts.append(pos)

        # Stop for the final message (EOF).  Same blank-line check, but
        # against the file tail instead of a "From " boundary.
        if from_positions:
            if size >= double_len and mm[size - double_len : size] == double_linesep:
                stops.append(size - linesep_len)
            else:
                stops.append(size)
    finally:
        mm.close()

    toc = dict(enumerate(zip(starts, stops, strict=True)))
    return toc, len(toc), size, _tombstoned_keys(path, toc)


def _tombstoned_keys(path: Path, toc: dict[int, tuple[int, int]]) -> set[int]:
    """Keys whose message carries the mbox ``D`` (deleted) flag.

    Deleting from an mbox marks the message rather than removing it, so
    that the positional keys of everything after it do not move — see
    :meth:`MboxMirrorRepository.delete_message`.  Recognising the mark
    therefore has to happen wherever the table of contents is built.

    Only each message's header block is examined, which keeps this to a
    bounded read per message rather than a pass over the whole file.
    """
    if not toc:
        return set()
    deleted: set[int] = set()
    linesep = _MBOX_LINESEP
    double_linesep = linesep + linesep
    with open(path, "rb") as fh:
        mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
    try:
        for key, (start, stop) in toc.items():
            header_end = mm.find(double_linesep, start, stop)
            block = mm[start : header_end if header_end >= 0 else stop]
            if _header_marks_deleted(bytes(block)):
                deleted.add(key)
    finally:
        mm.close()
    return deleted


def _header_marks_deleted(block: bytes) -> bool:
    """True when a header block carries the mbox ``D`` status code."""
    for line in block.split(_MBOX_LINESEP):
        lowered = line[:9].lower()
        if lowered.startswith((b"status:", b"x-status:")):
            _, _, value = line.partition(b":")
            if b"D" in value:
                return True
    return False


# ---------------------------------------------------------------------------
# Sidecar table of contents
# ---------------------------------------------------------------------------


# Building a table of contents reads the whole mbox twice: one pass for
# the ``From `` boundaries and a second, scattered one over each
# message's header block for its deleted mark.  On an archive folder of
# three gigabytes that is 2.5 s plus 8.2 s, and it is paid on the first
# access to the folder in every run -- for a table that is a pure
# function of the file's bytes and so did not need recomputing at all.
#
# The sidecar holds it, beside the mbox and named after it, and is
# accepted only when ``(st_size, st_mtime_ns)`` still match the file it
# was built from.  Every write Pony makes to an mbox goes through a
# flush that appends or rewrites, so both move; a sidecar that does not
# match is ignored and rebuilt.  That is what makes every failure mode
# here a slow read rather than a wrong one, and it is why nothing checks
# whether the file can be written: a read-only mirror rescans, and a
# directory that refuses the write keeps whatever is already there.
#
# It lives beside the mbox rather than under ``data_dir`` so that the
# mirror stays a self-contained directory -- one that can be copied,
# moved between profiles, or built into a read-only image with its
# indexes already in it.

_TOC_CACHE_MAGIC = b"PONYTOC1"
_TOC_CACHE_SUFFIX = ".toc"
#: magic, file size, file mtime_ns, message count, deleted count.
_TOC_CACHE_HEADER = struct.Struct("<8sQQQQ")


def _packed_u64(values: Sequence[int] | Iterator[int]) -> bytes:
    """*values* as little-endian unsigned 64-bit words."""
    packed = array.array("Q", values)
    if sys.byteorder == "big":
        packed.byteswap()
    return packed.tobytes()


def _unpacked_u64(blob: bytes, offset: int, count: int) -> array.array[int]:
    """``count`` little-endian unsigned 64-bit words read at *offset*."""
    packed = array.array("Q")
    packed.frombytes(blob[offset : offset + 8 * count])
    if sys.byteorder == "big":
        packed.byteswap()
    return packed


def _write_toc_cache(
    path: Path,
    *,
    toc: dict[int, tuple[int, int]],
    deleted: set[int],
    file_size: int,
    mtime_ns: int,
) -> None:
    """Write *toc* to *path* for a file of exactly that size and mtime.

    Best effort throughout: a mirror on a read-only mount, a full disk
    or a directory the user cannot write to all leave the caller with a
    working mailbox and no cache, which is the state it was in before.

    Keys are the ordinals ``0..n-1`` with no gap -- what
    :func:`_build_mbox_toc` produces and what a compaction renumbers to
    -- so only the two offsets are stored per message, in key order.  A
    table shaped any other way is not written, rather than written in a
    form that would read back wrong.
    """
    keys = sorted(toc)
    if keys != list(range(len(keys))):
        return
    blob = b"".join(
        (
            _TOC_CACHE_HEADER.pack(
                _TOC_CACHE_MAGIC, file_size, mtime_ns, len(keys), len(deleted)
            ),
            _packed_u64(toc[key][0] for key in keys),
            _packed_u64(toc[key][1] for key in keys),
            _packed_u64(sorted(deleted)),
        )
    )
    # Written aside and renamed, so a cache is never half a cache: a
    # reader either sees the previous one or this one.
    tmp = path.with_name(f"{path.name}.new")
    try:
        tmp.write_bytes(blob)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()


def _read_toc_cache(
    path: Path, *, file_size: int, mtime_ns: int
) -> tuple[dict[int, tuple[int, int]], set[int]] | None:
    """The cached table of contents for a file of this size and mtime.

    ``None`` whenever anything at all is off -- absent, truncated,
    written by another version, describing a different file, or holding
    an offset past its end.  The caller's fallback is a rescan, so being
    strict here costs one rebuild and buys the guarantee that a bad
    cache cannot be read as a good one.
    """
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    if len(blob) < _TOC_CACHE_HEADER.size:
        return None
    magic, size, mtime, count, deleted_count = _TOC_CACHE_HEADER.unpack_from(blob)
    if magic != _TOC_CACHE_MAGIC:
        return None
    if size != file_size or mtime != mtime_ns:
        return None
    if len(blob) != _TOC_CACHE_HEADER.size + 8 * (2 * count + deleted_count):
        return None
    offset = _TOC_CACHE_HEADER.size
    starts = _unpacked_u64(blob, offset, count)
    offset += 8 * count
    stops = _unpacked_u64(blob, offset, count)
    offset += 8 * count
    marks = _unpacked_u64(blob, offset, deleted_count)
    if count and (stops[-1] > file_size or starts[0] != 0):
        return None
    return {key: (starts[key], stops[key]) for key in range(count)}, set(marks)


def _rewrite_without(
    path: Path,
    *,
    toc: dict[int, tuple[int, int]],
    survivors: Sequence[int],
) -> dict[int, tuple[int, int]]:
    """Rewrite *path* holding only *survivors*, and report the new table.

    The surviving messages are copied as byte ranges rather than parsed
    into ``mailbox.mboxMessage`` objects and written back out.  Parsing
    them held the whole folder in memory at once -- measured at 1.11
    times the file's size, so a six-gigabyte archive folder asked for
    seven gigabytes -- and re-serialising a message is also how a mail
    store loses whatever the parser does not round-trip.  Copying bytes
    cannot do either.

    The framing matches ``mailbox.mbox``: a message's range runs from its
    ``From `` line to just before the blank line that separates it from
    the next, and the separator goes back in between messages.
    """
    new_toc: dict[int, tuple[int, int]] = {}
    tmp = path.with_name(f"{path.name}.compacting")
    try:
        with path.open("rb") as src, tmp.open("wb") as dest:
            for new_key, old_key in enumerate(survivors):
                start, stop = toc[old_key]
                if new_key:
                    dest.write(_MBOX_LINESEP)
                new_start = dest.tell()
                src.seek(start)
                remaining = stop - start
                while remaining > 0:
                    chunk = src.read(min(_COPY_CHUNK, remaining))
                    if not chunk:
                        break
                    dest.write(chunk)
                    remaining -= len(chunk)
                new_toc[new_key] = (new_start, dest.tell())
            dest.flush()
            os.fsync(dest.fileno())
        with contextlib.suppress(OSError):
            os.chmod(tmp, path.stat().st_mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    return new_toc


def _mbox_find_message_by_id(path: Path, message_id: str) -> bytes | None:
    """Return raw RFC 5322 bytes for *message_id* via direct mmap search.

    Avoids a full TOC scan when only one specific message is needed.
    Returns None when the answer is not unambiguous, and the caller falls
    back to the integer-key lookup.

    Three things have to hold before a hit counts, and none of them did:

    - The match must end where the header value ends.  A bare substring
      search made ``<abc@x>`` match the message whose id is
      ``<abc@x.longer>``.
    - It must be a header of *this* message, not text inside its body —
      a forwarded ``message/rfc822`` part carries the original's
      ``Message-ID:`` and shadowed the real one.
    - It must be the only match.  Duplicate Message-IDs are ordinary
      (resends, list copies) and the index allows them by design, so
      picking the first occurrence returned the wrong message roughly
      half the time.  Worse, the fast path only ran when the folder
      handle was closed, so the same keystroke gave different messages
      depending on what had been opened earlier in the session.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size == 0:
        return None

    needle = b"\nMessage-ID: " + message_id.encode()
    linesep = _MBOX_LINESEP
    linesep_len = len(linesep)
    double_linesep = linesep + linesep
    double_len = 2 * linesep_len

    with open(path, "rb") as fh:
        mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
    try:
        spans: list[tuple[int, int]] = []
        cursor = 0
        while True:
            hit = mm.find(needle, cursor)
            if hit < 0:
                break
            cursor = hit + 1
            # The value must end here, not merely start here.
            tail = mm[hit + len(needle) : hit + len(needle) + 1]
            if tail not in (b"\r", b"\n"):
                continue

            from_nl = mm.rfind(b"\nFrom ", 0, hit + 1)
            msg_start = 0 if from_nl < 0 else from_nl + 1

            next_nl = mm.find(b"\nFrom ", hit + 1)
            if next_nl < 0:
                if size >= double_len and (
                    mm[size - double_len : size] == double_linesep
                ):
                    msg_stop = size - linesep_len
                else:
                    msg_stop = size
            else:
                next_pos = next_nl + 1
                has_blank = next_pos >= double_len and (
                    mm[next_pos - double_len : next_pos] == double_linesep
                )
                msg_stop = next_pos - linesep_len if has_blank else next_pos

            # Header block ends at the first blank line; a hit past that
            # is body text, most likely an attached original message.
            header_end = mm.find(double_linesep, msg_start, msg_stop)
            if header_end >= 0 and hit > header_end:
                continue

            span = (msg_start, msg_stop)
            if span not in spans:
                spans.append(span)
                if len(spans) > 1:
                    # Ambiguous — let the caller resolve it by position.
                    return None

        if len(spans) != 1:
            return None
        msg_start, msg_stop = spans[0]

        # Skip the "From " envelope line; return RFC 5322 headers + body only.
        from_end = mm.find(b"\n", msg_start, msg_stop)
        if from_end < 0:
            return None
        return bytes(mm[from_end + 1 : msg_stop])
    finally:
        mm.close()


def _mbox_get_bytes(mbox: mailbox.mbox, key: int, storage_key: str) -> bytes:
    """Return the raw RFC 5322 bytes for *key* without touching the From line.

    ``mbox.get()`` decodes the "From " envelope line as pure ASCII, which
    raises ``UnicodeDecodeError`` on any non-ASCII byte in that line.
    ``get_file()`` returns a binary view of the message body (From line
    excluded when *from_* is False, the default) and never triggers that
    decode.
    """
    try:
        f = mbox.get_file(key)  # type: ignore[arg-type]  # typeshed: str; runtime: int
    except KeyError:
        raise KeyError(f"message not found: {storage_key}") from None
    try:
        return f.read()
    finally:
        f.close()


def _mbox_get_message(
    mbox: mailbox.mbox, key: int, storage_key: str
) -> mailbox.mboxMessage:
    """Return an mboxMessage for *key* without crashing on non-ASCII From lines.

    ``mbox.get()`` calls ``set_from(...decode('ASCII'))`` on the envelope line,
    which raises ``UnicodeDecodeError`` for non-ASCII mail.  This helper reads
    the raw bytes via ``_toc`` / ``_file`` and decodes the From line with
    ``errors='replace'`` so all mail is readable.
    """
    try:
        toc: dict[int, tuple[int, int]] = mbox._toc  # type: ignore[attr-defined]
        start, stop = toc[key]
    except KeyError:
        raise KeyError(f"message not found: {storage_key}") from None
    mbox._file.seek(start)  # type: ignore[attr-defined]
    raw = mbox._file.read(stop - start)  # type: ignore[attr-defined]
    from_line, sep, body = raw.partition(b"\n")
    parsed = BytesParser(policy=policy.compat32).parsebytes(body if sep else raw)
    msg = mailbox.mboxMessage(parsed)
    if from_line.startswith(b"From "):
        # The envelope line is routing metadata, not part of the
        # message, and another MUA may well have put non-ASCII in it.
        # Decoding with errors="replace" made reads work and every write
        # fail: U+FFFD is not encodable as ASCII, and the stdlib encodes
        # this line as ASCII when it writes the message back — so a
        # message like that could be read but never archived, moved or
        # flagged.  Keep only what survives the round trip.
        msg.set_from(from_line[5:].decode("ascii", errors="ignore"))
    return msg


# ---------------------------------------------------------------------------
# Flag helpers
# ---------------------------------------------------------------------------


def _maildir_flags(flags: frozenset[MessageFlag]) -> str:
    mapped: list[str] = []
    mapping = {
        MessageFlag.DRAFT: "D",
        MessageFlag.FLAGGED: "F",
        MessageFlag.ANSWERED: "R",
        MessageFlag.SEEN: "S",
        MessageFlag.DELETED: "T",
    }
    for flag in sorted(flags, key=lambda item: item.value):
        code = mapping.get(flag)
        if code is not None:
            mapped.append(code)
    return "".join(mapped)


def _set_mbox_flags(
    message: mailbox.mboxMessage, *, flags: frozenset[MessageFlag]
) -> None:
    """Write Status and X-Status headers onto an mbox message in-place."""
    status = "RO" if MessageFlag.SEEN in flags else "O"
    x_status_codes: list[str] = []
    mapping = {
        MessageFlag.ANSWERED: "A",
        MessageFlag.FLAGGED: "F",
        MessageFlag.DELETED: "D",
        MessageFlag.DRAFT: "T",
    }
    for flag in sorted(flags, key=lambda item: item.value):
        code = mapping.get(flag)
        if code is not None:
            x_status_codes.append(code)

    if "Status" in message:
        del message["Status"]
    if "X-Status" in message:
        del message["X-Status"]

    message["Status"] = status
    if x_status_codes:
        message["X-Status"] = "".join(x_status_codes)


_UNSAFE_PATH_RE = re.compile(r'[/\\<>:"|?*\x00-\x1f]')

_GLOB_META_RE = re.compile(r"([\[\]?*])")


def _glob_escape(name: str) -> str:
    """Escape glob meta-characters so *name* matches literally in Path.glob."""
    return _GLOB_META_RE.sub(r"[\1]", name)


def _sanitize_for_path(name: str) -> str:
    """Replace characters unsafe for filesystem paths with dots.

    Handles ``/``, ``\\``, and any other character that could cause
    path traversal or creation failures on Windows or Unix.
    """
    return _UNSAFE_PATH_RE.sub(".", name)


# ``,V=<uidvalidity>,U=<uid>`` ends the unique part of the name, and an
# info section may follow it: ``!2,S`` from Pony, which forces
# ``Maildir.colon = "!"``, or the standard ``:2,S`` from any other
# client that has flagged the file.  Reading only our own spelling made
# every message another MUA had touched look local-only to ``reindex``,
# and left the folder's UID watermark to be decided by whichever file
# that client had not flagged.
_UID_SUFFIX_RE = re.compile(r",V=(\d+),U=(\d+)(?:[:!][\w,=-]*)?\Z")


def uid_of(storage_key: str) -> tuple[int, int] | None:
    """Return ``(uid_validity, uid)`` encoded in *storage_key*, or None.

    Accepts a bare storage key and a filename on disk, flagged or not.
    None means the message has no server handle on disk: either it was
    stored before UIDs were recorded in the name, or it exists only
    locally and has never been APPENDed.
    """
    match = _UID_SUFFIX_RE.search(storage_key)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def encode_folder_name(folder_name: str) -> str:
    """Spell *folder_name* the way the mirror stores it on disk.

    Public because the sync planner has to recognise its own encoding:
    a mirror directory may be the sanitized form of a folder the server
    already has, which is not a folder to create.
    """
    return _sanitize_for_path(folder_name)


def _decode_folder_name(encoded: str) -> str:
    # Decoding is best-effort: some information is lost when multiple
    # different characters collapse to '.'.  For mbox this is used only
    # in list_folders which reconstructs folder names from filenames.
    return encoded
