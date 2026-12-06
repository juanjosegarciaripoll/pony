"""Conformance tests for mirror storage backends."""

from __future__ import annotations

import io
import mailbox
import unittest
from contextlib import AbstractContextManager
from email.message import EmailMessage
from pathlib import Path
from unittest import mock
from uuid import uuid4

from conftest import TMP_ROOT

from pony.mail.domain import FolderRef, MessageFlag
from pony.mail.protocols import MirrorRepository
from pony.mail.storage import (
    _MBOX_LINESEP,
    MaildirMirrorRepository,
    MboxMirrorRepository,
    _build_mbox_toc,
    _close_mbox_handles,
    uid_of,
)


def _rfc5322_message_bytes(subject: str, message_id: str) -> bytes:
    """Fixture bytes with an explicit RFC 5322 Message-ID header."""
    message = EmailMessage()
    message["From"] = "sender@example.com"
    message["To"] = "user@example.com"
    message["Subject"] = subject
    message["Message-ID"] = message_id
    message["Date"] = "Fri, 10 Apr 2026 10:00:00 +0000"
    message.set_content("sample body")
    return message.as_bytes()


class MirrorRepositoryConformanceMixin(unittest.TestCase):
    """Shared test cases that every mirror backend must pass.

    Inheriting from :class:`unittest.TestCase` makes all assertion methods
    available to the type checker without a ``TYPE_CHECKING`` guard.

    ``make_repository`` calls ``self.skipTest`` so that if the test runner
    discovers this class directly (which it will, because it is a ``TestCase``
    subclass), each test is reported as *skipped* rather than failing with
    ``NotImplementedError``.  ``skipTest`` is declared ``NoReturn`` in
    typeshed, which satisfies the ``-> MirrorRepository`` return type.

    Concrete test classes override ``make_repository`` and inherit nothing
    else from ``unittest.TestCase`` directly — they rely on this mixin's
    inheritance, avoiding diamond-MRO issues.
    """

    account_name = "personal"

    def make_repository(self) -> MirrorRepository:
        self.skipTest(
            "MirrorRepositoryConformanceMixin is abstract — override make_repository"
        )

    def test_interleaved_mutations_all_survive_one_flush(self) -> None:
        """Stores, flag writes and deletes may be freely interleaved.

        All three defer their commit so that a sync does not pay a whole
        rewrite per message, which means they queue up together — this
        pins that the deferred state is coherent when it is finally
        written, and that everything is readable before it is.
        """
        repository = self.make_repository()
        folder = FolderRef(account_name=self.account_name, folder_name="INBOX")

        alpha = repository.store_message(
            folder=folder, raw_message=_rfc5322_message_bytes("alpha", "<a@x>")
        )
        bravo = repository.store_message(
            folder=folder, raw_message=_rfc5322_message_bytes("bravo", "<b@x>")
        )
        repository.set_flags(
            folder=folder, storage_key=alpha, flags=frozenset({MessageFlag.SEEN})
        )
        charlie = repository.store_message(
            folder=folder, raw_message=_rfc5322_message_bytes("charlie", "<c@x>")
        )
        repository.delete_message(folder=folder, storage_key=bravo)
        delta = repository.store_message(
            folder=folder, raw_message=_rfc5322_message_bytes("delta", "<d@x>")
        )

        # Everything still readable before anything is committed.
        for key, subject in ((alpha, "alpha"), (charlie, "charlie"), (delta, "delta")):
            body = repository.get_message_bytes(folder=folder, storage_key=key)
            self.assertIn(subject.encode(), body)

        repository.flush_writes()

        keys = set(repository.list_messages(folder=folder))
        self.assertEqual({alpha, charlie, delta}, keys & {alpha, charlie, delta})
        self.assertNotIn(bravo, keys)
        self.assertIn(
            b"alpha",
            repository.get_message_bytes(folder=folder, storage_key=alpha),
        )

    def test_a_listing_comes_back_in_storage_order(self) -> None:
        """Every backend lists keys in the order they are cheapest to read.

        Twelve messages is the smallest count that tells storage order
        from text order, which puts ``"10"`` and ``"11"`` ahead of
        ``"2"``.  ``storage_order`` must agree with the listing, and must
        put a shuffled copy of it back.
        """
        repository = self.make_repository()
        folder = FolderRef(account_name=self.account_name, folder_name="INBOX")
        for n in range(12):
            _ = repository.store_message(
                folder=folder, raw_message=sample_message_bytes(f"msg-{n}")
            )
        repository.flush_writes()

        listed = tuple(repository.list_messages(folder=folder))
        self.assertEqual(len(listed), 12)
        self.assertEqual(repository.storage_order(listed), listed)
        self.assertEqual(repository.storage_order(reversed(listed)), listed)

    def test_store_list_read_delete_cycle(self) -> None:
        repository = self.make_repository()
        folder = FolderRef(account_name=self.account_name, folder_name="INBOX")

        storage_key = repository.store_message(
            folder=folder, raw_message=sample_message_bytes("hello")
        )
        listed = repository.list_messages(folder=folder)
        self.assertEqual(listed, (storage_key,))

        payload = repository.get_message_bytes(
            folder=folder,
            storage_key=storage_key,
        )
        self.assertIn(b"Subject: hello", payload)

        repository.delete_message(folder=folder, storage_key=storage_key)
        self.assertEqual(repository.list_messages(folder=folder), ())

    def test_set_flags_roundtrip(self) -> None:
        repository = self.make_repository()
        folder = FolderRef(account_name=self.account_name, folder_name="INBOX")
        storage_key = repository.store_message(
            folder=folder, raw_message=sample_message_bytes("flag-test")
        )

        repository.set_flags(
            folder=folder,
            storage_key=storage_key,
            flags=frozenset({MessageFlag.SEEN, MessageFlag.FLAGGED}),
        )
        # Maildir may rename the file (adding a flag suffix), changing the
        # "storage_key" the backend exposes via list_messages.  Re-read
        # via list_messages to get the currently-valid key.
        updated_keys = repository.list_messages(folder=folder)
        self.assertEqual(len(updated_keys), 1)
        payload = repository.get_message_bytes(
            folder=folder,
            storage_key=updated_keys[0],
        )
        self.assertIn(b"Subject: flag-test", payload)

    def test_move_message_to_folder_relocates_bytes(self) -> None:
        repository = self.make_repository()
        inbox = FolderRef(account_name=self.account_name, folder_name="INBOX")
        storage_key = repository.store_message(
            folder=inbox,
            raw_message=sample_message_bytes("to-archive"),
        )

        new_key = repository.move_message_to_folder(
            folder=inbox,
            storage_key=storage_key,
            target_folder="Archive",
        )

        self.assertEqual(repository.list_messages(folder=inbox), ())
        archive = FolderRef(
            account_name=self.account_name,
            folder_name="Archive",
        )
        self.assertEqual(len(repository.list_messages(folder=archive)), 1)

        payload = repository.get_message_bytes(
            folder=archive,
            storage_key=new_key,
        )
        self.assertIn(b"Subject: to-archive", payload)

    def test_move_message_preserves_retrievability(self) -> None:
        """Retrieval with the returned key works; with the old key fails.

        Regression test: any caller that stashes the pre-move storage_key
        and tries to reuse it after a move must get an explicit error,
        not a silent no-op or a stale read.  Maildir and mbox both must
        honour this — even though Maildir happens to preserve the key
        across moves, the contract is "use the returned key".
        """
        repository = self.make_repository()
        inbox = FolderRef(account_name=self.account_name, folder_name="INBOX")
        storage_key = repository.store_message(
            folder=inbox,
            raw_message=sample_message_bytes("moving"),
        )
        archive = FolderRef(
            account_name=self.account_name,
            folder_name="Archive",
        )
        new_key = repository.move_message_to_folder(
            folder=inbox,
            storage_key=storage_key,
            target_folder="Archive",
        )

        payload = repository.get_message_bytes(
            folder=archive,
            storage_key=new_key,
        )
        self.assertIn(b"Subject: moving", payload)

        # Looking in the old folder for the old key must fail.
        with self.assertRaises(KeyError):
            repository.get_message_bytes(
                folder=inbox,
                storage_key=storage_key,
            )

    def test_retrieval_uses_storage_key_not_rfc5322_id(self) -> None:
        """The returned storage_key must be distinct from the RFC 5322 id.

        Regression test for the mirror identity bug: any caller that
        confuses ``MessageRef.message_id`` (= RFC 5322 id for IMAP-synced
        mail) with the backend's own storage_key will silently fail.
        This test pins that the backend does NOT use the RFC 5322 header
        as its internal key, so callers cannot accidentally get it right.
        """
        repository = self.make_repository()
        folder = FolderRef(account_name=self.account_name, folder_name="INBOX")
        rfc5322_id = "<distinct-rfc5322-id@example.com>"
        raw = _rfc5322_message_bytes("probe", rfc5322_id)
        storage_key = repository.store_message(folder=folder, raw_message=raw)
        self.assertNotEqual(
            storage_key,
            rfc5322_id,
            "storage_key must not be the RFC 5322 Message-ID header",
        )
        payload = repository.get_message_bytes(
            folder=folder,
            storage_key=storage_key,
        )
        self.assertIn(rfc5322_id.encode(), payload)

    def test_move_message_to_same_folder_is_noop(self) -> None:
        repository = self.make_repository()
        inbox = FolderRef(account_name=self.account_name, folder_name="INBOX")
        storage_key = repository.store_message(
            folder=inbox,
            raw_message=sample_message_bytes("stay"),
        )
        result = repository.move_message_to_folder(
            folder=inbox,
            storage_key=storage_key,
            target_folder="INBOX",
        )
        self.assertEqual(result, storage_key)
        self.assertEqual(len(repository.list_messages(folder=inbox)), 1)

    def test_create_folder_makes_empty_folder_visible(self) -> None:
        repository = self.make_repository()
        repository.create_folder(
            account_name=self.account_name,
            folder_name="Projects",
        )
        names = [
            f.folder_name
            for f in repository.list_folders(
                account_name=self.account_name,
            )
        ]
        self.assertIn("Projects", names)

    def test_create_folder_is_idempotent(self) -> None:
        repository = self.make_repository()
        repository.create_folder(
            account_name=self.account_name,
            folder_name="Archive",
        )
        repository.create_folder(
            account_name=self.account_name,
            folder_name="Archive",
        )
        names = [
            f.folder_name
            for f in repository.list_folders(
                account_name=self.account_name,
            )
        ]
        self.assertEqual(names.count("Archive"), 1)


class MaildirMirrorRepositoryTestCase(MirrorRepositoryConformanceMixin):
    """Run conformance tests against Maildir backend."""

    def make_repository(self) -> MirrorRepository:
        root = TMP_ROOT / "storage" / "maildir" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        return MaildirMirrorRepository(account_name=self.account_name, root_dir=root)


class MboxMirrorRepositoryTestCase(MirrorRepositoryConformanceMixin):
    """Run conformance tests against mbox backend."""

    def make_repository(self) -> MirrorRepository:
        root = TMP_ROOT / "storage" / "mbox" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        return MboxMirrorRepository(account_name=self.account_name, root_dir=root)


def sample_message_bytes(subject: str) -> bytes:
    """Create deterministic RFC 5322 fixture bytes."""
    message = EmailMessage()
    message["From"] = "sender@example.com"
    message["To"] = "user@example.com"
    message["Subject"] = subject
    message["Date"] = "Fri, 10 Apr 2026 10:00:00 +0000"
    message.set_content("sample body")
    return message.as_bytes()


class BuildMboxTocTestCase(unittest.TestCase):
    """``_build_mbox_toc`` must match ``mailbox.mbox._generate_toc`` exactly.

    The TUI's first-message preview path assigns the result directly to
    ``mbox._toc`` (and friends), so any divergence in start/stop offsets
    would corrupt every read.
    """

    def _build_fixture(
        self, subjects: list[str]
    ) -> tuple[dict[int, tuple[int, int]], int, int]:
        root = TMP_ROOT / "storage" / "mbox-toc" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        path = root / "fixture.mbox"
        mb = mailbox.mbox(str(path), create=True)
        for subject in subjects:
            mb.add(mailbox.mboxMessage(sample_message_bytes(subject)))
        mb.flush()
        mb.close()

        # Stdlib reference: open fresh, force toc.
        ref = mailbox.mbox(str(path), create=False)
        ref._generate_toc()  # type: ignore[attr-defined]
        ref_toc = dict(ref._toc)  # type: ignore[attr-defined]
        ref_next: int = ref._next_key  # type: ignore[attr-defined]
        ref_filelen: int = ref._file_length  # type: ignore[attr-defined]
        ref.close()

        toc, next_key, file_length, deleted = _build_mbox_toc(path)
        self.assertEqual(toc, ref_toc)
        self.assertEqual(next_key, ref_next)
        self.assertEqual(file_length, ref_filelen)
        # Fixtures carry no deleted marks; the stdlib has no equivalent
        # to compare against, so assert the fourth value separately.
        self.assertEqual(deleted, set())
        return toc, next_key, file_length

    def test_empty_mbox(self) -> None:
        toc, next_key, file_length = self._build_fixture([])
        self.assertEqual(toc, {})
        self.assertEqual(next_key, 0)
        self.assertEqual(file_length, 0)

    def test_single_message(self) -> None:
        toc, next_key, _ = self._build_fixture(["only"])
        self.assertEqual(set(toc), {0})
        self.assertEqual(next_key, 1)

    def test_multiple_messages(self) -> None:
        toc, next_key, _ = self._build_fixture(
            ["first", "second", "third", "fourth", "fifth"]
        )
        self.assertEqual(set(toc), {0, 1, 2, 3, 4})
        self.assertEqual(next_key, 5)
        # Offsets must be strictly monotonic and disjoint.
        prev_stop = -1
        for k in sorted(toc):
            start, stop = toc[k]
            self.assertGreaterEqual(start, prev_stop)
            self.assertLess(start, stop)
            prev_stop = stop


class MboxMessageByIdTest(unittest.TestCase):
    """Tests for the mbox message_id fast-path and the handle flush."""

    def test_get_message_bytes_with_message_id_fast_path(self) -> None:
        """Providing message_id triggers the mmap fast path when mbox is not open."""
        from uuid import uuid4

        from pony.mail.domain import FolderRef
        from pony.mail.storage import MboxMirrorRepository

        root = TMP_ROOT / "mbox-mid" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        mirror = MboxMirrorRepository(account_name="acct", root_dir=root)
        folder = FolderRef(account_name="acct", folder_name="INBOX")

        msg = EmailMessage()
        msg["From"] = "alice@example.com"
        msg["To"] = "bob@example.com"
        msg["Subject"] = "Fast path test"
        msg["Date"] = "Mon, 1 Jan 2024 12:00:00 +0000"
        msg["Message-ID"] = "<fast-path-test@example.com>"
        msg.set_content("body content")
        raw = msg.as_bytes()

        key = mirror.store_message(folder=folder, raw_message=raw)
        mirror.flush_writes()

        # Force a fresh mirror instance to ensure the mbox is not cached
        mirror2 = MboxMirrorRepository(account_name="acct", root_dir=root)
        result = mirror2.get_message_bytes(
            folder=folder,
            storage_key=key,
            message_id="<fast-path-test@example.com>",
        )
        self.assertIn(b"Fast path test", result)

    def test_get_message_bytes_with_unknown_message_id_falls_back(self) -> None:
        """When message_id is not found via mmap, fallback returns correct bytes."""
        from uuid import uuid4

        from pony.mail.domain import FolderRef
        from pony.mail.storage import MboxMirrorRepository

        root = TMP_ROOT / "mbox-mid-fb" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        mirror = MboxMirrorRepository(account_name="acct", root_dir=root)
        folder = FolderRef(account_name="acct", folder_name="INBOX")

        msg = EmailMessage()
        msg["From"] = "alice@example.com"
        msg["To"] = "bob@example.com"
        msg["Subject"] = "Fallback test"
        msg["Date"] = "Mon, 1 Jan 2024 12:00:00 +0000"
        msg["Message-ID"] = "<fallback-test@example.com>"
        msg.set_content("fallback body")
        raw = msg.as_bytes()

        key = mirror.store_message(folder=folder, raw_message=raw)
        mirror.flush_writes()

        mirror2 = MboxMirrorRepository(account_name="acct", root_dir=root)
        # Pass a non-matching message_id - should fall back to key lookup
        result = mirror2.get_message_bytes(
            folder=folder,
            storage_key=key,
            message_id="<no-such-id@example.com>",
        )
        self.assertIn(b"Fallback test", result)

    def test_the_open_handles_are_flushed_when_the_mirror_goes(self) -> None:
        """The finalizer is the flush, and running it twice is harmless.

        It is called directly rather than by dropping the repository,
        because what has to be exercised is the function the finalizer
        holds -- the one that flushes without retaining anything.
        """
        from uuid import uuid4

        from pony.mail.domain import FolderRef
        from pony.mail.storage import MboxMirrorRepository

        root = TMP_ROOT / "mbox-gc" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        mirror = MboxMirrorRepository(account_name="acct", root_dir=root)
        folder = FolderRef(account_name="acct", folder_name="INBOX")

        msg = EmailMessage()
        msg["From"] = "x@x.com"
        msg["To"] = "y@y.com"
        msg["Date"] = "Mon, 1 Jan 2024 12:00:00 +0000"
        msg["Message-ID"] = "<gc-test@example.com>"
        msg.set_content("gc body")
        mirror.store_message(folder=folder, raw_message=msg.as_bytes())

        # Open the mbox by reading
        mirror.get_message_bytes(
            folder=folder,
            storage_key="0",
        )
        # What `weakref.finalize` in `__init__` will call, early.
        mirror._finalizer()  # noqa: SLF001
        # And again, with no handles left: a finalizer may run twice.
        mirror._finalizer()  # noqa: SLF001

    def test_repository_is_not_retained_until_process_exit(self) -> None:
        """The cleanup registration must not keep the repository alive."""
        import gc
        import weakref
        from uuid import uuid4

        from pony.mail.storage import MboxMirrorRepository

        root = TMP_ROOT / "mbox-finalizer" / uuid4().hex
        mirror = MboxMirrorRepository(account_name="acct", root_dir=root)
        repository_ref = weakref.ref(mirror)

        del mirror
        gc.collect()

        self.assertIsNone(repository_ref())


class MboxDirectLookupTestCase(unittest.TestCase):
    """Edge cases of the mmap-based single-message lookup."""

    def _mbox_path(self, body: bytes) -> object:

        root = TMP_ROOT / "mbox-lookup" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        path: Path = root / "folder.mbox"
        path.write_bytes(body)
        return path

    def test_missing_file_returns_none(self) -> None:
        from pathlib import Path

        from pony.mail.storage import _mbox_find_message_by_id

        missing = Path(TMP_ROOT / "mbox-lookup" / uuid4().hex / "absent.mbox")
        self.assertIsNone(_mbox_find_message_by_id(missing, "<a@example.com>"))

    def test_empty_file_returns_none(self) -> None:
        from pony.mail.storage import _mbox_find_message_by_id

        path = self._mbox_path(b"")
        self.assertIsNone(_mbox_find_message_by_id(path, "<a@example.com>"))  # type: ignore[arg-type]

    def test_absent_message_id_returns_none(self) -> None:
        from pony.mail.storage import _mbox_find_message_by_id

        path = self._mbox_path(
            b"From sender@example.com\nMessage-ID: <other@example.com>\n\nbody\n\n"
        )
        self.assertIsNone(_mbox_find_message_by_id(path, "<a@example.com>"))  # type: ignore[arg-type]

    def test_last_message_without_trailing_blank_line(self) -> None:
        from pony.mail.storage import _mbox_find_message_by_id

        path = self._mbox_path(
            b"From sender@example.com\nMessage-ID: <last@example.com>\n\nbody\n"
        )
        found = _mbox_find_message_by_id(path, "<last@example.com>")  # type: ignore[arg-type]
        assert found is not None
        self.assertIn(b"<last@example.com>", found)
        self.assertNotIn(b"From sender@example.com", found)

    def test_message_followed_by_another_is_bounded(self) -> None:
        from pony.mail.storage import _mbox_find_message_by_id

        path = self._mbox_path(
            b"From a@example.com\nMessage-ID: <first@example.com>\n\nfirst body\n\n"
            b"From b@example.com\nMessage-ID: <second@example.com>\n\nsecond body\n\n"
        )
        found = _mbox_find_message_by_id(path, "<first@example.com>")  # type: ignore[arg-type]
        assert found is not None
        self.assertIn(b"first body", found)
        self.assertNotIn(b"second body", found)

    def test_envelope_line_without_newline_returns_none(self) -> None:
        from pony.mail.storage import _mbox_find_message_by_id

        # A hit with no newline terminating the "From " envelope line.
        path = self._mbox_path(b"From x\rMessage-ID: <trunc@example.com>")
        self.assertIsNone(_mbox_find_message_by_id(path, "<trunc@example.com>"))  # type: ignore[arg-type]


class MboxMiscTestCase(unittest.TestCase):
    """Small mbox repository paths not exercised by the conformance suite."""

    def _repo(self) -> MboxMirrorRepository:
        root = TMP_ROOT / "mbox-misc" / uuid4().hex
        return MboxMirrorRepository(account_name="acct", root_dir=root)

    def test_unknown_account_is_rejected(self) -> None:
        repo = self._repo()
        with self.assertRaises(ValueError):
            repo.list_messages(
                folder=FolderRef(account_name="other", folder_name="INBOX")
            )

    def test_storage_order_is_position_order_not_text_order(self) -> None:
        repo = self._repo()
        keys = tuple(str(n) for n in range(12))
        self.assertEqual(repo.storage_order(reversed(keys)), keys)
        self.assertEqual(repo.storage_order(("2", "10", "1")), ("1", "2", "10"))

    def test_storage_order_tolerates_a_key_that_is_not_a_position(self) -> None:
        """Changing an account's ``mirror.format`` leaves foreign keys behind.

        Those rows reach the ordering on their way to being pruned, so
        they sort after every real position instead of raising.
        """
        repo = self._repo()
        self.assertEqual(
            repo.storage_order(("2", "1763052000.M1P2.host", "10")),
            ("2", "10", "1763052000.M1P2.host"),
        )

    def test_folder_mtime_of_absent_folder_is_zero(self) -> None:
        repo = self._repo()
        mtime = repo.folder_mtime_ns(
            folder=FolderRef(account_name="acct", folder_name="NeverCreated")
        )
        self.assertEqual(mtime, 0)

    def test_folder_mtime_tracks_writes(self) -> None:
        repo = self._repo()
        folder = FolderRef(account_name="acct", folder_name="INBOX")
        repo.create_folder(account_name="acct", folder_name="INBOX")
        repo.store_message(
            folder=folder,
            raw_message=_rfc5322_message_bytes("Subject", "<m@example.com>"),
        )
        self.assertGreater(repo.folder_mtime_ns(folder=folder), 0)


class MaildirShutdownTestCase(unittest.TestCase):
    """The async write pool must release cleanly and be idempotent."""

    def test_a_repository_that_could_not_open_its_root_collects_cleanly(self) -> None:
        """A half-built repository used to raise again while being collected.

        ``__init__`` makes its directories before it sets the write
        queue up, so a root it cannot create -- a file in the way, a
        read-only parent -- left an object whose ``__del__`` then went
        looking for attributes that were never assigned.  The
        ``AttributeError`` surfaced as "Exception ignored in __del__" at
        an unrelated moment, on top of the error the caller was already
        handling.
        """
        import gc
        import sys

        blocked = TMP_ROOT / "maildir-blocked" / uuid4().hex
        blocked.parent.mkdir(parents=True, exist_ok=True)
        blocked.write_text("a file where the mirror root should be\n")
        unraisable: list[object] = []
        hook = sys.unraisablehook
        sys.unraisablehook = unraisable.append
        try:
            try:
                MaildirMirrorRepository(account_name="acct", root_dir=blocked)
            except OSError:
                # The traceback -- and the half-built object in its
                # frame -- is released at the end of this block.
                pass
            else:
                self.fail("a file in the way must fail the construction")
            gc.collect()
        finally:
            sys.unraisablehook = hook

        self.assertEqual(unraisable, [])

    def test_shutdown_is_idempotent(self) -> None:
        root = TMP_ROOT / "maildir-shutdown" / uuid4().hex
        repo = MaildirMirrorRepository(account_name="acct", root_dir=root)
        folder = FolderRef(account_name="acct", folder_name="INBOX")
        repo.create_folder(account_name="acct", folder_name="INBOX")
        # The async path is what allocates the write pool that _shutdown frees.
        repo.store_message_async(
            folder=folder,
            raw_message=_rfc5322_message_bytes("Subject", "<s@example.com>"),
        )

        repo._shutdown()
        repo._shutdown()

    def test_a_write_that_failed_is_raised_once_and_not_at_shutdown(self) -> None:
        """``flush_writes`` is who gets told; the exit path has nobody."""
        import concurrent.futures

        root = TMP_ROOT / "maildir-shutdown-fail" / uuid4().hex
        repo = MaildirMirrorRepository(account_name="acct", root_dir=root)
        failed: concurrent.futures.Future[int] = concurrent.futures.Future()
        failed.set_exception(OSError("disk full"))
        repo._writes.futures.append(failed)  # noqa: SLF001

        with self.assertRaises(OSError):
            repo.flush_writes()

        # And again, with nobody to report to: shutting down a mirror
        # whose write failed must not raise out of a finalizer.
        failed_again: concurrent.futures.Future[int] = concurrent.futures.Future()
        failed_again.set_exception(OSError("disk full"))
        repo._writes.futures.append(failed_again)  # noqa: SLF001
        repo._shutdown()


class MaildirMissingKeyTestCase(unittest.TestCase):
    """Operations against a storage_key with no file behind it.

    The index is authoritative, so a row can outlive its mirror file —
    after an external tool prunes the maildir, or a partially-restored
    backup.  Every lookup must raise ``KeyError`` naming the key rather
    than fail obscurely deeper down.
    """

    def _repo(self) -> MaildirMirrorRepository:
        root = TMP_ROOT / "maildir-missing" / uuid4().hex
        repo = MaildirMirrorRepository(account_name="acct", root_dir=root)
        repo.create_folder(account_name="acct", folder_name="INBOX")
        return repo

    def test_reading_an_absent_key_raises(self) -> None:
        repo = self._repo()
        folder = FolderRef(account_name="acct", folder_name="INBOX")

        with self.assertRaises(KeyError):
            repo.get_message_bytes(folder=folder, storage_key="not-there")

    def test_setting_flags_on_an_absent_key_raises(self) -> None:
        repo = self._repo()
        folder = FolderRef(account_name="acct", folder_name="INBOX")

        with self.assertRaises(KeyError):
            repo.set_flags(
                folder=folder,
                storage_key="not-there",
                flags=frozenset({MessageFlag.SEEN}),
            )

    def test_moving_an_absent_key_raises(self) -> None:
        repo = self._repo()
        folder = FolderRef(account_name="acct", folder_name="INBOX")
        repo.create_folder(account_name="acct", folder_name="Archive")

        with self.assertRaises(KeyError):
            repo.move_message_to_folder(
                folder=folder,
                storage_key="not-there",
                target_folder="Archive",
            )

    def test_an_unknown_account_is_rejected(self) -> None:
        repo = self._repo()

        with self.assertRaises(ValueError) as ctx:
            repo.list_folders(account_name="someone-else")

        self.assertIn("unknown account", str(ctx.exception))


class MaildirDirectoryCacheTestCase(unittest.TestCase):
    """The three places that made a Maildir's directories are one.

    `_ensured_dirs` exists so a folder's ``cur``/``new``/``tmp`` are
    created once per process.  One of the three copies of that loop
    created them without recording it, so the cache kept saying the
    folder had never been seen and the next write did the work again.
    """

    def test_opening_a_folder_records_that_its_directories_exist(self) -> None:
        root = TMP_ROOT / "maildir-cache" / uuid4().hex
        repo = MaildirMirrorRepository(account_name="acct", root_dir=root)

        repo._open_maildir(folder_name="Later")  # noqa: SLF001

        self.assertIn("Later", repo._ensured_dirs)  # noqa: SLF001
        for subdir in ("cur", "new", "tmp"):
            self.assertTrue((root / ".Later" / subdir).is_dir())


class MaildirFolderListingTestCase(unittest.TestCase):
    """``list_folders`` reads the maildir layout off disk."""

    def test_stray_files_and_dotfiles_are_not_folders(self) -> None:
        """Only ``.name`` *directories* count; a bare ``.`` name does not."""
        root = TMP_ROOT / "maildir-listing" / uuid4().hex
        repo = MaildirMirrorRepository(account_name="acct", root_dir=root)
        repo.create_folder(account_name="acct", folder_name="Archive")

        # A dotfile (not a directory) and a directory named just "." —
        # both must be ignored rather than become folders.
        (root / ".uidvalidity").write_text("1", encoding="utf-8")

        names = {ref.folder_name for ref in repo.list_folders(account_name="acct")}

        self.assertIn("INBOX", names)
        self.assertIn("Archive", names)
        self.assertNotIn("uidvalidity", names)
        self.assertNotIn("", names)


class MboxEmptyMailboxTestCase(unittest.TestCase):
    """An mbox file with no messages must list as empty, not crash."""

    def test_listing_an_empty_mbox_returns_nothing(self) -> None:
        root = TMP_ROOT / "mbox-empty" / uuid4().hex
        repo = MboxMirrorRepository(account_name="acct", root_dir=root)
        repo.create_folder(account_name="acct", folder_name="INBOX")
        folder = FolderRef(account_name="acct", folder_name="INBOX")

        self.assertEqual(repo.list_messages(folder=folder), ())

    def test_inbox_is_listed_even_when_only_other_mboxes_exist(self) -> None:
        root = TMP_ROOT / "mbox-folders" / uuid4().hex
        repo = MboxMirrorRepository(account_name="acct", root_dir=root)
        repo.create_folder(account_name="acct", folder_name="Archive")

        names = {ref.folder_name for ref in repo.list_folders(account_name="acct")}

        self.assertIn("INBOX", names)
        self.assertIn("Archive", names)

    def test_reading_an_absent_key_raises(self) -> None:
        root = TMP_ROOT / "mbox-missing" / uuid4().hex
        repo = MboxMirrorRepository(account_name="acct", root_dir=root)
        repo.create_folder(account_name="acct", folder_name="INBOX")
        folder = FolderRef(account_name="acct", folder_name="INBOX")
        repo.store_message(
            folder=folder,
            raw_message=_rfc5322_message_bytes("Present", "<present@example.com>"),
        )

        with self.assertRaises(KeyError):
            repo.get_message_bytes(folder=folder, storage_key="9999")


class MirrorProtocolCompletenessTest(unittest.TestCase):
    """The deferred-write pair belongs to the interface.

    The sync engine used to look for ``store_message_async`` and
    ``flush_writes`` with ``getattr`` because the protocol did not
    declare them.  Any backend that did not happen to have them was
    silently downgraded to one synchronous write per message, with no
    error and no way to notice.  Declaring them means the engine calls
    them outright and a backend missing them fails type-checking.
    """

    def test_both_methods_are_declared_on_the_protocol(self) -> None:
        for name in ("store_message_async", "flush_writes"):
            with self.subTest(method=name):
                self.assertTrue(hasattr(MirrorRepository, name))

    def test_every_shipped_backend_implements_them(self) -> None:
        for backend in (MaildirMirrorRepository, MboxMirrorRepository):
            for name in ("store_message_async", "flush_writes"):
                with self.subTest(backend=backend.__name__, method=name):
                    self.assertIsNot(
                        getattr(backend, name),
                        getattr(MirrorRepository, name),
                        f"{backend.__name__} must define {name}, not inherit the stub",
                    )


class MboxMessageIdFastPathTest(unittest.TestCase):
    """The Message-ID shortcut must return the message that was asked for.

    ``get_message_bytes`` takes a Message-ID so the reader can skip a
    full TOC scan, and the TUI message view passes one. The shortcut ran
    a bare substring search and returned the first hit, so it answered
    with the wrong message in three separate ways — and only when the
    folder handle happened to be closed, so the same keystroke could
    give different messages depending on what had been opened earlier.
    """

    def _folder(self) -> FolderRef:
        return FolderRef(account_name="personal", folder_name="INBOX")

    def _build(self, messages: list[bytes]) -> tuple[MboxMirrorRepository, list[str]]:
        root = TMP_ROOT / "mbox-fastpath" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        writer = MboxMirrorRepository(account_name="personal", root_dir=root)
        keys = [
            writer.store_message(folder=self._folder(), raw_message=raw)
            for raw in messages
        ]
        writer.flush_writes()
        # A fresh repository, so no handle is cached and the shortcut is
        # eligible — which is the only situation it ever ran in.
        return MboxMirrorRepository(account_name="personal", root_dir=root), keys

    def _subject(self, raw: bytes) -> str:
        for line in raw.split(b"\n"):
            if line.startswith(b"Subject:"):
                return line.split(b": ", 1)[1].decode().strip()
        return ""

    def _message(self, subject: str, message_id: str, body: str = "body") -> bytes:
        message = EmailMessage()
        message["From"] = "sender@example.com"
        message["To"] = "user@example.com"
        message["Subject"] = subject
        message["Message-ID"] = message_id
        message.set_content(body)
        return message.as_bytes()

    def test_a_duplicate_message_id_resolves_by_position(self) -> None:
        # Resends and list copies share a Message-ID; the index allows
        # duplicates by design, so the first hit is not the answer.
        reader, keys = self._build(
            [
                self._message("FIRST COPY", "<dup@example.com>"),
                self._message("SECOND COPY", "<dup@example.com>"),
            ]
        )
        raw = reader.get_message_bytes(
            folder=self._folder(),
            storage_key=keys[1],
            message_id="<dup@example.com>",
        )
        self.assertEqual(self._subject(raw), "SECOND COPY")

    def test_a_forwarded_copy_does_not_shadow_the_real_message(self) -> None:
        wrapper = self._message(
            "FWD WRAPPER",
            "<wrap@example.com>",
            "see below\n\nMessage-ID: <inner@example.com>\nquoted text",
        )
        reader, keys = self._build(
            [wrapper, self._message("INNER STANDALONE", "<inner@example.com>")]
        )
        raw = reader.get_message_bytes(
            folder=self._folder(),
            storage_key=keys[1],
            message_id="<inner@example.com>",
        )
        self.assertEqual(self._subject(raw), "INNER STANDALONE")

    def test_an_id_that_prefixes_a_longer_one_is_not_matched(self) -> None:
        reader, keys = self._build(
            [
                self._message("LONGER ID", "<abc@example.com.longer>"),
                self._message("EXACT ID", "<abc@example.com>"),
            ]
        )
        raw = reader.get_message_bytes(
            folder=self._folder(),
            storage_key=keys[1],
            message_id="<abc@example.com>",
        )
        self.assertEqual(self._subject(raw), "EXACT ID")

    def test_an_unambiguous_id_still_takes_the_shortcut(self) -> None:
        reader, keys = self._build(
            [
                self._message("ALPHA", "<alpha@example.com>"),
                self._message("BETA", "<beta@example.com>"),
            ]
        )
        raw = reader.get_message_bytes(
            folder=self._folder(),
            storage_key=keys[0],
            message_id="<alpha@example.com>",
        )
        self.assertEqual(self._subject(raw), "ALPHA")


class MboxOrdinalStabilityTest(unittest.TestCase):
    """An mbox storage_key must still name the same message after a restart.

    A key here is the message's ordinal position. Removing a message
    renumbers everything after it — silently, on the next open, long
    after the index recorded the old numbers, so rows pointed at their
    neighbours. Deletion therefore marks the message and leaves it in
    place; only ``compact_folder`` renumbers, and it says how.
    """

    folder = FolderRef(account_name="personal", folder_name="INBOX")

    def _root(self) -> Path:
        root = TMP_ROOT / "mbox-ordinals" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _seed(self, root: Path, count: int) -> list[str]:
        writer = MboxMirrorRepository(account_name="personal", root_dir=root)
        keys = [
            writer.store_message(
                folder=self.folder,
                raw_message=_rfc5322_message_bytes(f"M{i}", f"<m{i}@x>"),
            )
            for i in range(count)
        ]
        writer.flush_writes()
        return keys

    def _subjects_by_key(self, root: Path) -> dict[str, str]:
        """Reopen from scratch, as a later process would."""
        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        out: dict[str, str] = {}
        for key in reader.list_messages(folder=self.folder):
            raw = reader.get_message_bytes(folder=self.folder, storage_key=key)
            for line in raw.split(b"\n"):
                if line.startswith(b"Subject:"):
                    out[key] = line.split(b": ", 1)[1].decode().strip()
                    break
        return out

    def test_a_delete_does_not_move_the_other_keys(self) -> None:
        root = self._root()
        keys = self._seed(root, 5)
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        mirror.delete_message(folder=self.folder, storage_key=keys[1])
        mirror.flush_writes()

        after = self._subjects_by_key(root)
        self.assertNotIn("M1", after.values())
        for index in (0, 2, 3, 4):
            self.assertEqual(after[str(index)], f"M{index}")

    def test_a_deleted_key_behaves_as_absent(self) -> None:
        root = self._root()
        keys = self._seed(root, 3)
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        mirror.delete_message(folder=self.folder, storage_key=keys[1])
        mirror.flush_writes()

        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertNotIn(keys[1], reader.list_messages(folder=self.folder))
        with self.assertRaises(KeyError):
            reader.get_message_bytes(folder=self.folder, storage_key=keys[1])
        with self.assertRaises(KeyError):
            reader.set_flags(
                folder=self.folder,
                storage_key=keys[1],
                flags=frozenset({MessageFlag.SEEN}),
            )

    def test_appending_after_a_delete_does_not_reuse_the_hole(self) -> None:
        root = self._root()
        keys = self._seed(root, 3)
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        mirror.delete_message(folder=self.folder, storage_key=keys[1])
        mirror.store_message(
            folder=self.folder, raw_message=_rfc5322_message_bytes("NEW", "<n@x>")
        )
        mirror.flush_writes()

        after = self._subjects_by_key(root)
        self.assertEqual(after["0"], "M0")
        self.assertEqual(after["2"], "M2")
        self.assertEqual(after["3"], "NEW")

    def test_a_flag_write_does_not_move_keys(self) -> None:
        root = self._root()
        keys = self._seed(root, 4)
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        mirror.set_flags(
            folder=self.folder,
            storage_key=keys[1],
            flags=frozenset({MessageFlag.SEEN}),
        )
        mirror.flush_writes()
        after = self._subjects_by_key(root)
        self.assertEqual([after[str(i)] for i in range(4)], ["M0", "M1", "M2", "M3"])

    def test_compaction_reports_where_every_surviving_key_moved(self) -> None:
        root = self._root()
        keys = self._seed(root, 5)
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        mirror.delete_message(folder=self.folder, storage_key=keys[1])
        mirror.delete_message(folder=self.folder, storage_key=keys[3])
        mirror.flush_writes()

        compactor = MboxMirrorRepository(account_name="personal", root_dir=root)
        before = self._subjects_by_key(root)
        remap = compactor.compact_folder(folder=self.folder)

        self.assertEqual(remap, {"0": "0", "2": "1", "4": "2"})
        after = self._subjects_by_key(root)
        # Every surviving key maps to the message it used to name.
        for old, new in remap.items():
            self.assertEqual(after[new], before[old])
        self.assertEqual(len(after), 3)

    def test_compacting_with_nothing_deleted_is_a_noop(self) -> None:
        root = self._root()
        self._seed(root, 3)
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(mirror.compact_folder(folder=self.folder), {})
        self.assertEqual(len(self._subjects_by_key(root)), 3)


class MboxConcurrentWriterTest(unittest.TestCase):
    """A second writer must not lose the first one's mail.

    Two Pony instances on one mbox mirror is a supported arrangement.
    A handle caches the table of contents, so a writer that has been
    idle holds a picture of the file from before the other appended —
    and a flush rewrites the file from that picture. Locking alone does
    not help: the stale view is still stale once the lock is granted.
    """

    folder = FolderRef(account_name="personal", folder_name="INBOX")

    def _root(self) -> Path:
        root = TMP_ROOT / "mbox-concurrent" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _subjects(self, root: Path) -> set[str]:
        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        found = set()
        for key in reader.list_messages(folder=self.folder):
            raw = reader.get_message_bytes(folder=self.folder, storage_key=key)
            for line in raw.split(b"\n"):
                if line.startswith(b"Subject:"):
                    found.add(line.split(b": ", 1)[1].decode().strip())
                    break
        return found

    def test_a_flag_write_does_not_drop_another_writers_append(self) -> None:
        root = self._root()
        first = MboxMirrorRepository(account_name="personal", root_dir=root)
        keys = [
            first.store_message(
                folder=self.folder,
                raw_message=_rfc5322_message_bytes(f"own {i}", f"<own{i}@x>"),
            )
            for i in range(2)
        ]
        first.flush_writes()

        # A second instance delivers while the first holds its handle.
        second = MboxMirrorRepository(account_name="personal", root_dir=root)
        second.store_message(
            folder=self.folder,
            raw_message=_rfc5322_message_bytes("from the other", "<other@x>"),
        )
        second.flush_writes()

        first.set_flags(
            folder=self.folder,
            storage_key=keys[0],
            flags=frozenset({MessageFlag.SEEN}),
        )
        first.flush_writes()

        self.assertEqual(self._subjects(root), {"own 0", "own 1", "from the other"})

    def test_a_store_does_not_drop_another_writers_append(self) -> None:
        root = self._root()
        first = MboxMirrorRepository(account_name="personal", root_dir=root)
        first.store_message(
            folder=self.folder, raw_message=_rfc5322_message_bytes("own", "<own@x>")
        )
        first.flush_writes()

        second = MboxMirrorRepository(account_name="personal", root_dir=root)
        second.store_message(
            folder=self.folder,
            raw_message=_rfc5322_message_bytes("from the other", "<other@x>"),
        )
        second.flush_writes()

        first.store_message(
            folder=self.folder, raw_message=_rfc5322_message_bytes("later", "<later@x>")
        )
        first.flush_writes()

        self.assertEqual(self._subjects(root), {"own", "from the other", "later"})

    def test_a_delete_does_not_drop_another_writers_append(self) -> None:
        root = self._root()
        first = MboxMirrorRepository(account_name="personal", root_dir=root)
        keys = [
            first.store_message(
                folder=self.folder,
                raw_message=_rfc5322_message_bytes(f"own {i}", f"<own{i}@x>"),
            )
            for i in range(2)
        ]
        first.flush_writes()

        second = MboxMirrorRepository(account_name="personal", root_dir=root)
        second.store_message(
            folder=self.folder,
            raw_message=_rfc5322_message_bytes("from the other", "<other@x>"),
        )
        second.flush_writes()

        first.delete_message(folder=self.folder, storage_key=keys[1])
        first.flush_writes()

        self.assertEqual(self._subjects(root), {"own 0", "from the other"})


class MaildirUidNamingTestCase(unittest.TestCase):
    """The Maildir filename records the server handle.

    ``,V=<uidvalidity>,U=<uid>`` makes the mirror self-describing: the
    index can be rebuilt from it without the server, a re-download of
    the same UID reuses the same name instead of adding a duplicate,
    and *absence* of ``,U=`` marks a message that exists only here.
    """

    def setUp(self) -> None:
        self.root = TMP_ROOT / "uid-names" / uuid4().hex
        self.mirror = MaildirMirrorRepository(
            account_name="acct",
            root_dir=self.root,
        )
        self.folder = FolderRef(account_name="acct", folder_name="INBOX")

    def _store(self, subject: str, **kwargs: object) -> str:
        return self.mirror.store_message(
            folder=self.folder,
            raw_message=_rfc5322_message_bytes(subject, f"<{subject}@x>"),
            **kwargs,  # type: ignore[arg-type]
        )

    def test_a_downloaded_message_carries_its_handle(self) -> None:
        key = self._store("fetched", uid=42, uid_validity=7)
        self.assertEqual(uid_of(key), (7, 42))

    def test_a_locally_composed_message_carries_none(self) -> None:
        self.assertIsNone(uid_of(self._store("mine")))

    def test_the_handle_survives_a_flag_change(self) -> None:
        key = self._store("flagged", uid=5, uid_validity=1)
        self.mirror.set_flags(
            folder=self.folder,
            storage_key=key,
            flags=frozenset({MessageFlag.SEEN}),
        )
        self.assertIn(
            b"Subject: flagged",
            self.mirror.get_message_bytes(
                folder=self.folder,
                storage_key=key,
            ),
        )
        self.assertEqual(uid_of(key), (1, 5))

    def test_a_name_another_client_flagged_still_carries_its_handle(self) -> None:
        """The case a shared mirror is made of.

        Pony forces ``Maildir.colon = "!"`` and writes its own flags as
        ``!2,S``, so only its own spelling used to parse.  Any file the
        other client had flagged carries the standard ``:2,S``, and
        ``uid_of`` returned None for it: ``reindex`` then indexed
        current-epoch messages as local-only -- upload candidates --
        and took the folder's UID watermark from whichever file that
        client had happened not to touch.
        """
        key = self._store("theirs", uid=200, uid_validity=99)
        # The foreign name is built, not created on disk.  `uid_of`
        # reads a name rather than a file, and ``:`` cannot appear in a
        # Windows filename at all -- which is the whole reason Pony
        # writes ``!`` -- so renaming a real file to the standard
        # spelling fails there with `WinError 123` before the parsing
        # this test is about is ever reached.
        self.assertEqual(uid_of(f"{key}:2,S"), (99, 200))
        self.assertEqual(uid_of(f"{key}!2,FS"), (99, 200))
        # A plain key, and anything that is not an info section, are
        # unchanged.
        self.assertEqual(uid_of(key), (99, 200))
        self.assertIsNone(uid_of(f"{key}:2,S/elsewhere"))
        self.assertIsNone(uid_of("1234.5.6"))

    def test_a_handle_learned_later_is_stamped_on(self) -> None:
        """APPEND supplies the UID after the message is already stored."""
        key = self._store("appended")
        new_key = self.mirror.stamp_uid(
            folder=self.folder,
            storage_key=key,
            uid=99,
            uid_validity=7,
        )
        self.assertEqual(uid_of(new_key), (7, 99))
        self.assertIn(
            b"Subject: appended",
            self.mirror.get_message_bytes(
                folder=self.folder,
                storage_key=new_key,
            ),
        )
        self.assertEqual(self.mirror.list_messages(folder=self.folder), (new_key,))

    def test_stamping_a_message_that_already_has_one_is_a_no_op(self) -> None:
        key = self._store("already", uid=1, uid_validity=1)
        self.assertEqual(
            self.mirror.stamp_uid(
                folder=self.folder,
                storage_key=key,
                uid=2,
                uid_validity=1,
            ),
            key,
        )

    def test_stamping_a_file_that_is_gone_returns_the_key(self) -> None:
        self.assertEqual(
            self.mirror.stamp_uid(
                folder=self.folder,
                storage_key="1791559062.0.1.absent",
                uid=3,
                uid_validity=1,
            ),
            "1791559062.0.1.absent",
        )

    def test_names_do_not_collide_under_a_burst(self) -> None:
        """The old recipe repeated within a microsecond and overwrote.

        ``{time}.{pid}`` is constant inside one process apart from the
        microsecond, which two consecutive calls can share: 20,000 names
        yielded 9,172 distinct ones, so a write silently replaced an
        earlier message.  The counter is what makes the name unique.
        """
        keys = {self._store("burst") for _ in range(2000)}
        self.assertEqual(len(keys), 2000)
        self.assertEqual(len(self.mirror.list_messages(folder=self.folder)), 2000)

    def test_a_key_without_a_handle_parses_as_none(self) -> None:
        for key in (
            "1791559062.871266.4.914244",
            "1791559062.871266.4.914244,V=1",
            "1791559062.871266.4.914244,U=5",
            "",
        ):
            with self.subTest(key=key):
                self.assertIsNone(uid_of(key))


class MboxUidNamingTestCase(unittest.TestCase):
    """An mbox key is a position, so it cannot carry a handle."""

    def setUp(self) -> None:
        self.root = TMP_ROOT / "uid-names-mbox" / uuid4().hex
        self.root.mkdir(parents=True, exist_ok=True)
        self.mirror = MboxMirrorRepository(account_name="acct", root_dir=self.root)
        self.folder = FolderRef(account_name="acct", folder_name="INBOX")

    def test_storing_with_a_handle_is_accepted_and_ignored(self) -> None:
        key = self.mirror.store_message(
            folder=self.folder,
            raw_message=_rfc5322_message_bytes("m", "<m@x>"),
            uid=42,
            uid_validity=7,
        )
        self.assertIsNone(uid_of(key))
        self.assertEqual(
            self.mirror.stamp_uid(
                folder=self.folder,
                storage_key=key,
                uid=42,
                uid_validity=7,
            ),
            key,
        )


class PendingWriteBoundTestCase(unittest.TestCase):
    """Async mirror writes must not pile a folder's mail into memory.

    ``store_message_async`` hands back a key before the bytes are on
    disk, which is what lets the sync keep fetching.  The executor's
    queue is unbounded, though, and every queued task holds its message
    body — so without a bound the memory cost of a folder grew with the
    folder.
    """

    def test_a_caller_waits_once_the_queue_is_full(self) -> None:
        from pony.mail.storage import _MAX_PENDING_WRITES

        root = TMP_ROOT / "pending-bound" / uuid4().hex
        mirror = MaildirMirrorRepository(account_name="acct", root_dir=root)
        folder = FolderRef(account_name="acct", folder_name="INBOX")
        mirror.create_folder(account_name="acct", folder_name="INBOX")

        for n in range(_MAX_PENDING_WRITES * 4):
            mirror.store_message_async(
                folder=folder,
                raw_message=f"Subject: m{n}\r\n\r\nbody\r\n".encode(),
            )
            self.assertLessEqual(
                len(mirror._writes.futures),  # noqa: SLF001
                _MAX_PENDING_WRITES,
            )

        mirror.flush_writes()
        self.assertEqual(
            len(mirror.list_messages(folder=folder)),
            _MAX_PENDING_WRITES * 4,
        )


def _subject_of(raw: bytes) -> str:
    """The Subject of a raw message, for identifying one in a test."""
    for line in raw.split(b"\n"):
        if line.startswith(b"Subject:"):
            return line.split(b":", 1)[1].decode().strip()
    return ""


class _RewriteCounter:
    """Counts the mbox flushes that copy the whole file.

    ``_singlefileMailbox.flush`` returns after an ``fsync`` when messages
    were only appended, and copies every message into a replacement file
    when any was *set*.  A tombstone is a set, so the difference between
    the two is the difference between a free commit and a whole rewrite
    of the folder -- which is the thing these tests are about, and is
    invisible from the outside.
    """

    def __init__(self) -> None:
        self.count = 0

    def __enter__(self) -> _RewriteCounter:
        original = mailbox._singlefileMailbox.flush  # noqa: SLF001
        counter = self

        def flush(mailbox_self: mailbox._singlefileMailbox) -> None:  # noqa: SLF001
            if mailbox_self._pending:  # noqa: SLF001  # pyright: ignore[reportAttributeAccessIssue]
                counter.count += 1
            original(mailbox_self)

        self._patch = mock.patch.object(
            mailbox._singlefileMailbox,  # noqa: SLF001
            "flush",
            flush,
        )
        self._patch.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._patch.stop()


class MboxTocCacheTest(unittest.TestCase):
    """The table of contents is cached beside the mbox it describes.

    Building one reads the whole file twice: a pass for the ``From ``
    boundaries and a scattered one over every message's header block for
    its deleted mark.  On a three-gigabyte archive folder that is 2.5 s
    plus 8.2 s, and it was paid on the first access to the folder in
    every run -- for a table that is a pure function of the file's bytes
    and so never needed recomputing at all.

    Validity is ``(st_size, st_mtime_ns)``, which is what makes a cache
    safe to keep beside data: a mismatch is ignored and rebuilt, so
    every failure here is a slow read rather than a wrong one.
    """

    folder = FolderRef(account_name="personal", folder_name="INBOX")

    def _seed(self, label: str, count: int = 4) -> Path:
        root = TMP_ROOT / "mbox-toc-cache" / f"{label}-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        writer = MboxMirrorRepository(account_name="personal", root_dir=root)
        for index in range(count):
            writer.store_message(
                folder=self.folder,
                raw_message=_rfc5322_message_bytes(f"M{index}", f"<m{index}@x>"),
            )
        writer.flush_writes()
        return root

    @staticmethod
    def _cache_file(root: Path) -> Path:
        return root / "INBOX.mbox.toc"

    @staticmethod
    def _no_scanning() -> AbstractContextManager[mock.MagicMock]:
        """Fail the test if the file gets scanned."""
        return mock.patch(
            "pony.mail.storage._build_mbox_toc",
            side_effect=AssertionError("the mbox was scanned again"),
        )

    def test_opening_a_folder_writes_the_sidecar(self) -> None:
        root = self._seed("written")
        self._cache_file(root).unlink()

        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(len(reader.list_messages(folder=self.folder)), 4)
        self.assertTrue(self._cache_file(root).exists())

    def test_a_later_open_does_not_scan_the_file(self) -> None:
        """The whole point: the second run of the day pays nothing."""
        root = self._seed("reused")
        with self._no_scanning():
            reader = MboxMirrorRepository(account_name="personal", root_dir=root)
            keys = reader.list_messages(folder=self.folder)
            subjects = [
                _subject_of(
                    reader.get_message_bytes(folder=self.folder, storage_key=key)
                )
                for key in keys
            ]
        self.assertEqual(keys, ("0", "1", "2", "3"))
        self.assertEqual(subjects, ["M0", "M1", "M2", "M3"])

    def test_a_cache_describing_a_different_file_is_ignored(self) -> None:
        """Another writer appended, so the cached offsets are short."""
        root = self._seed("stale")
        path = root / "INBOX.mbox"
        with path.open("ab") as handle:
            handle.write(
                _MBOX_LINESEP
                + b"From extra@x Mon Jan  1 00:00:00 2020\n"
                + b"Subject: M4\n\nbody\n"
            )

        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(len(reader.list_messages(folder=self.folder)), 5)

    def test_a_corrupt_cache_is_rebuilt_rather_than_trusted(self) -> None:
        root = self._seed("corrupt")
        self._cache_file(root).write_bytes(b"not a table of contents")

        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(len(reader.list_messages(folder=self.folder)), 4)

    def test_a_truncated_cache_is_rebuilt_rather_than_trusted(self) -> None:
        """Right stamp, missing body: the length check is what catches it."""
        root = self._seed("truncated")
        cache = self._cache_file(root)
        cache.write_bytes(cache.read_bytes()[:-8])

        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(len(reader.list_messages(folder=self.folder)), 4)

    def test_a_cache_that_cannot_be_written_costs_only_the_scan(self) -> None:
        """What a read-only mirror looks like from here."""
        root = self._seed("unwritable")
        cache = self._cache_file(root)
        cache.unlink()
        # A directory where the file belongs: every read and every write
        # of it raises, which is the shape of the failure to survive.
        cache.mkdir()

        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(len(reader.list_messages(folder=self.folder)), 4)

    def test_the_deleted_marks_come_back_from_the_cache(self) -> None:
        """A tombstone is part of the table, so it has to round-trip.

        Without it a cached open would show a deleted message as present
        -- the one way this cache could be worse than no cache at all.
        """
        root = self._seed("tombstones")
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        mirror.delete_message(folder=self.folder, storage_key="1")
        mirror.flush_writes()

        with self._no_scanning():
            reader = MboxMirrorRepository(account_name="personal", root_dir=root)
            self.assertEqual(reader.list_messages(folder=self.folder), ("0", "2", "3"))

    def test_a_compaction_leaves_a_cache_for_the_file_it_wrote(self) -> None:
        root = self._seed("compacted")
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        mirror.delete_message(folder=self.folder, storage_key="1")
        mirror.flush_writes()

        compactor = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(
            compactor.compact_folder(folder=self.folder),
            {"0": "0", "2": "1", "3": "2"},
        )

        with self._no_scanning():
            reader = MboxMirrorRepository(account_name="personal", root_dir=root)
            keys = reader.list_messages(folder=self.folder)
            subjects = [
                _subject_of(
                    reader.get_message_bytes(folder=self.folder, storage_key=key)
                )
                for key in keys
            ]
        self.assertEqual(keys, ("0", "1", "2"))
        self.assertEqual(subjects, ["M0", "M2", "M3"])


class MboxMoveDefersItsRewriteTest(unittest.TestCase):
    """A move tombstones the source, and a tombstone costs a rewrite.

    Flushing inside the move therefore rewrote the whole source file
    once per message moved -- 5.6 s each on a three-gigabyte archive
    folder, so four and a half minutes to delete fifty marked messages.
    Deletion already deferred its flush for exactly this reason; moving
    did not, and `mailbox_ops.flush_mirror` is where the batch lands.
    """

    folder = FolderRef(account_name="personal", folder_name="INBOX")

    def _seed(self, count: int) -> tuple[Path, list[str]]:
        root = TMP_ROOT / "mbox-move-flush" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        writer = MboxMirrorRepository(account_name="personal", root_dir=root)
        writer.create_folder(account_name="personal", folder_name="Archive")
        keys = [
            writer.store_message(
                folder=self.folder,
                raw_message=_rfc5322_message_bytes(f"M{index}", f"<m{index}@x>"),
            )
            for index in range(count)
        ]
        writer.flush_writes()
        return root, keys

    def test_five_moves_rewrite_the_source_once(self) -> None:
        root, keys = self._seed(5)
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)

        with _RewriteCounter() as rewrites:
            for key in keys:
                mirror.move_message_to_folder(
                    folder=self.folder,
                    storage_key=key,
                    target_folder="Archive",
                )
            self.assertEqual(rewrites.count, 0, "the move must not commit")
            mirror.flush_writes()
            self.assertEqual(rewrites.count, 1, "the batch must commit once")

    def test_the_moves_all_land_once_the_batch_commits(self) -> None:
        """Deferred is not lost: a later process sees every one of them."""
        root, keys = self._seed(5)
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        for key in keys:
            mirror.move_message_to_folder(
                folder=self.folder,
                storage_key=key,
                target_folder="Archive",
            )
        mirror.flush_writes()

        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        archive = FolderRef(account_name="personal", folder_name="Archive")
        self.assertEqual(reader.list_messages(folder=self.folder), ())
        moved = [
            _subject_of(reader.get_message_bytes(folder=archive, storage_key=key))
            for key in reader.list_messages(folder=archive)
        ]
        self.assertEqual(sorted(moved), ["M0", "M1", "M2", "M3", "M4"])


class MboxCompactionFidelityTest(unittest.TestCase):
    """Compaction copies bytes rather than re-serialising messages.

    Parsing every survivor into a ``mailbox.mboxMessage`` and writing it
    back held the whole folder in memory at once -- measured at 1.11
    times the file's size, so a six-gigabyte archive folder asked for
    seven gigabytes and was killed before it finished on a box with two.
    It also cannot be trusted to give back what it was handed: the
    envelope line here is not ASCII, and the parser that reads it
    replaces what it cannot decode.
    """

    folder = FolderRef(account_name="personal", folder_name="INBOX")

    #: A ``From `` line with a non-ASCII address in it, which is read
    #: back with ``errors="replace"`` and so cannot survive a parse.
    _MESSAGES = (
        b"From alvaro@example.com Mon Jan  1 00:00:00 2020\n"
        b"From: alvaro@example.com\nSubject: M0\n\nfirst body\n",
        b"From dup@example.com Mon Jan  1 00:00:00 2020\n"
        b"From: dup@example.com\nSubject: M1\n\nsecond body\n",
        b"From \xc3\xa1lvaro@example.com Mon Jan  1 00:00:00 2020\n"
        b"From: \xc3\xa1lvaro@example.com\nSubject: M2\n\nthird body\n",
    )

    def test_every_survivor_keeps_its_bytes_exactly(self) -> None:
        root = TMP_ROOT / "mbox-compact-bytes" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        path = root / "INBOX.mbox"
        path.write_bytes(_MBOX_LINESEP.join(self._MESSAGES))

        before = path.read_bytes()
        before_toc, _next, _length, _deleted = _build_mbox_toc(path)
        expected = [
            before[start:stop]
            for key, (start, stop) in sorted(before_toc.items())
            if key != 1
        ]

        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        mirror.delete_message(folder=self.folder, storage_key="1")
        mirror.flush_writes()
        compactor = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(
            compactor.compact_folder(folder=self.folder), {"0": "0", "2": "1"}
        )

        after = path.read_bytes()
        after_toc, _next, _length, after_deleted = _build_mbox_toc(path)
        got = [after[start:stop] for _key, (start, stop) in sorted(after_toc.items())]
        self.assertEqual(got, expected)
        self.assertEqual(after_deleted, set())
        # The non-ASCII envelope line is the one a parse would have eaten.
        self.assertIn(b"\xc3\xa1lvaro@example.com", after)


class MboxShutdownNoticeTest(unittest.TestCase):
    """The shutdown notice belongs to a shutdown with something to lose.

    It printed for any open handle at all, so reading a folder and
    quitting announced "do not interrupt" over a flush that had nothing
    to write.  A warning that cries wolf on every read is one a reader
    learns to ignore, including in the one case it exists for.
    """

    folder = FolderRef(account_name="personal", folder_name="INBOX")

    def _seeded(self) -> Path:
        root = TMP_ROOT / "mbox-shutdown-notice" / uuid4().hex
        root.mkdir(parents=True, exist_ok=True)
        writer = MboxMirrorRepository(account_name="personal", root_dir=root)
        writer.store_message(
            folder=self.folder,
            raw_message=_rfc5322_message_bytes("M0", "<m0@x>"),
        )
        writer.flush_writes()
        return root

    def test_reading_a_folder_and_quitting_says_nothing(self) -> None:
        root = self._seeded()
        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(len(reader.list_messages(folder=self.folder)), 1)

        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            _close_mbox_handles(reader._open_handles)  # noqa: SLF001

        self.assertEqual(stderr.getvalue(), "")

    def test_an_uncommitted_change_is_still_announced(self) -> None:
        """A deferred tombstone is exactly what the notice is there for."""
        root = self._seeded()
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        mirror.delete_message(folder=self.folder, storage_key="0")

        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            _close_mbox_handles(mirror._open_handles)  # noqa: SLF001

        self.assertIn("do not interrupt", stderr.getvalue())
        # And it did the work it warned about.
        reader = MboxMirrorRepository(account_name="personal", root_dir=root)
        self.assertEqual(reader.list_messages(folder=self.folder), ())

    def test_an_append_not_yet_synced_is_announced(self) -> None:
        """``store_message`` flushes, so reach the state underneath it."""
        root = self._seeded()
        mirror = MboxMirrorRepository(account_name="personal", root_dir=root)
        handle = mirror._open_mbox(folder_name="INBOX")  # noqa: SLF001
        handle.add(mailbox.mboxMessage(_rfc5322_message_bytes("M1", "<m1@x>")))

        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            _close_mbox_handles(mirror._open_handles)  # noqa: SLF001

        self.assertIn("do not interrupt", stderr.getvalue())
