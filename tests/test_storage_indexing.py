"""Tests for mirror-to-index ingestion."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from uuid import uuid4

from conftest import TMP_ROOT

from pony.mail.domain import (
    FolderRef,
    IndexedMessage,
    MessageFlag,
    MessageRef,
    MessageStatus,
    SearchQuery,
)
from pony.mail.index_store import SqliteIndexRepository
from pony.mail.storage import MaildirMirrorRepository, MboxMirrorRepository
from pony.mail.storage_indexing import (
    RescanResult,
    ingest_account_from_mirror,
    rescan_local_account,
)


class StorageIndexingTestCase(unittest.TestCase):
    """Validate mapping from mirror storage location into index rows."""

    def test_ingest_account_from_mirror_indexes_message(self) -> None:
        root = TMP_ROOT / "storage-indexing" / uuid4().hex
        mirror_root = root / "mirror"
        data_root = root / "data"
        mirror_root.mkdir(parents=True, exist_ok=True)
        data_root.mkdir(parents=True, exist_ok=True)

        mirror = MaildirMirrorRepository(account_name="personal", root_dir=mirror_root)
        folder = FolderRef(account_name="personal", folder_name="INBOX")
        _ = mirror.store_message(folder=folder, raw_message=sample_message_bytes())

        index = SqliteIndexRepository(database_path=data_root / "index.sqlite3")
        index.initialize()

        upserted = ingest_account_from_mirror(
            mirror_repository=mirror,
            index_repository=index,
            account_name="personal",
        )
        self.assertEqual(upserted, 1)

        hits = index.search(query=SearchQuery(text="indexed"), account_name="personal")
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].storage_key)


class RescanLocalAccountTestCase(unittest.TestCase):
    """Validate the delta-rescan used for local accounts at TUI startup."""

    def _setup(self) -> tuple[MaildirMirrorRepository, SqliteIndexRepository]:
        root = TMP_ROOT / "storage-indexing-rescan" / uuid4().hex
        mirror_root = root / "mirror"
        data_root = root / "data"
        mirror_root.mkdir(parents=True, exist_ok=True)
        data_root.mkdir(parents=True, exist_ok=True)
        mirror = MaildirMirrorRepository(account_name="local", root_dir=mirror_root)
        index = SqliteIndexRepository(database_path=data_root / "index.sqlite3")
        index.initialize()
        return mirror, index

    def test_ingests_new_files_and_skips_already_indexed(self) -> None:
        mirror, index = self._setup()
        folder = FolderRef(account_name="local", folder_name="INBOX")
        key_a = mirror.store_message(folder=folder, raw_message=sample_message_bytes())

        announce_calls: list[RescanResult] = []
        scan_calls: list[str] = []
        result = rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
            on_folder_scan=scan_calls.append,
            on_plan=announce_calls.append,
        )
        self.assertEqual(result, RescanResult(added=1, removed=0))
        self.assertEqual(announce_calls, [RescanResult(added=1, removed=0)])
        # on_folder_scan must fire during the plan phase even when nothing
        # has been indexed yet — that's how the user gets liveness during
        # a slow first-time walk over big mbox files.
        self.assertIn("INBOX", scan_calls)

        # Second pass sees the same file — no work, no announcement.
        announce_calls.clear()
        result = rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
            on_plan=announce_calls.append,
        )
        self.assertEqual(result, RescanResult(added=0, removed=0))
        self.assertEqual(announce_calls, [])

        # Add a second file; announcement fires once before progress callbacks.
        key_b = mirror.store_message(folder=folder, raw_message=sample_message_bytes())
        self.assertNotEqual(key_a, key_b)
        progress_calls: list[tuple[str, int, int]] = []
        announce_calls.clear()
        result = rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
            on_plan=announce_calls.append,
            progress=lambda f, c, t: progress_calls.append((f, c, t)),
        )
        self.assertEqual(result, RescanResult(added=1, removed=0))
        self.assertEqual(announce_calls, [RescanResult(added=1, removed=0)])
        self.assertEqual(progress_calls, [("INBOX", 1, 1)])

    def test_prunes_rows_whose_files_vanished(self) -> None:
        mirror, index = self._setup()
        folder = FolderRef(account_name="local", folder_name="INBOX")
        key = mirror.store_message(folder=folder, raw_message=sample_message_bytes())
        rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
        )

        mirror.delete_message(folder=folder, storage_key=key)
        result = rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
        )
        self.assertEqual(result, RescanResult(added=0, removed=1))
        self.assertEqual(
            list(index.list_folder_messages(folder=folder)),
            [],
        )

    def test_preserves_pending_rows_with_empty_storage_key(self) -> None:
        """``uid=NULL`` + empty ``storage_key`` rows are pending appends —
        they must survive a rescan that sees no matching file on disk."""
        mirror, index = self._setup()
        folder = FolderRef(account_name="local", folder_name="INBOX")
        pending = IndexedMessage(
            message_ref=MessageRef(
                account_name="local",
                folder_name="INBOX",
                id=0,
            ),
            message_id="<pending@example.com>",
            sender="me@example.com",
            recipients="you@example.com",
            cc="",
            subject="pending append",
            body_text="",
            storage_key="",
            local_flags=frozenset({MessageFlag.DRAFT}),
            base_flags=frozenset(),
            local_status=MessageStatus.ACTIVE,
            received_at=datetime.now(UTC),
        )
        index.insert_message(message=pending)

        result = rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
        )
        self.assertEqual(result, RescanResult(added=0, removed=0))
        survivors = list(index.list_folder_messages(folder=folder))
        self.assertEqual(len(survivors), 1)
        self.assertEqual(survivors[0].storage_key, "")


class ScanStateFastPathTestCase(unittest.TestCase):
    """Folders whose mtime hasn't advanced since the last scan must be
    skipped entirely — that's what makes big cold archives usable."""

    def _setup(self) -> tuple[MaildirMirrorRepository, SqliteIndexRepository]:
        root = TMP_ROOT / "scan-state" / uuid4().hex
        mirror_root = root / "mirror"
        data_root = root / "data"
        mirror_root.mkdir(parents=True, exist_ok=True)
        data_root.mkdir(parents=True, exist_ok=True)
        mirror = MaildirMirrorRepository(account_name="local", root_dir=mirror_root)
        index = SqliteIndexRepository(database_path=data_root / "index.sqlite3")
        index.initialize()
        return mirror, index

    def test_unchanged_folder_is_skipped_on_second_pass(self) -> None:
        mirror, index = self._setup()
        folder = FolderRef(account_name="local", folder_name="INBOX")
        mirror.store_message(folder=folder, raw_message=sample_message_bytes())

        state: dict[str, int] = {}
        # First pass indexes the file and stamps the folder's mtime.
        result = rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
            scan_state=state,
        )
        self.assertEqual(result, RescanResult(added=1, removed=0))
        self.assertIn("INBOX", state)
        stamped_mtime = state["INBOX"]

        # Second pass: folder untouched, mtime matches, so the on-disk
        # listing must be skipped — prove it by making list_messages
        # throw, and rely on the fast path to never call it.
        import pony.mail.storage as storage_mod

        orig_list = storage_mod.MaildirMirrorRepository.list_messages

        def _boom(
            _self: MaildirMirrorRepository,
            *,
            folder: FolderRef,
        ) -> tuple[str, ...]:
            raise AssertionError(
                f"list_messages called on unchanged folder {folder.folder_name!r}",
            )

        try:
            storage_mod.MaildirMirrorRepository.list_messages = _boom  # type: ignore[assignment,method-assign]
            result = rescan_local_account(
                mirror_repository=mirror,
                index_repository=index,
                account_name="local",
                scan_state=state,
            )
        finally:
            storage_mod.MaildirMirrorRepository.list_messages = orig_list  # type: ignore[method-assign]
        self.assertEqual(result, RescanResult(added=0, removed=0))
        # Entry preserved unchanged.
        self.assertEqual(state["INBOX"], stamped_mtime)

    def test_mtime_advance_invalidates_cached_entry(self) -> None:
        mirror, index = self._setup()
        folder = FolderRef(account_name="local", folder_name="INBOX")
        mirror.store_message(folder=folder, raw_message=sample_message_bytes())

        state: dict[str, int] = {}
        rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
            scan_state=state,
        )
        first_mtime = state["INBOX"]

        # Simulate an out-of-band arrival by (a) adding a new file and
        # (b) bumping the folder's mtime explicitly — the latter is
        # needed because filesystem clocks can coalesce back-to-back
        # writes onto the same tick on Windows.
        import os
        import time

        mirror.store_message(folder=folder, raw_message=sample_message_bytes())
        future = time.time_ns() + 1_000_000_000  # 1 s in the future
        future_sec = future / 1_000_000_000
        folder_path = mirror._maildir_folder_path("INBOX")  # noqa: SLF001
        os.utime(folder_path / "new", (future_sec, future_sec))

        result = rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
            scan_state=state,
        )
        self.assertEqual(result, RescanResult(added=1, removed=0))
        self.assertGreater(state["INBOX"], first_mtime)


class ProjectedFieldsTestCase(unittest.TestCase):
    """`rescan` reads the projected field list twice; it is one list.

    One reading notices that a row no longer matches its file, the other
    copies the difference across.  They were written out separately, so
    a field added to one and not the other was either never noticed or
    copied without the rest -- and nothing failed, because both lists
    parse.
    """

    def _row(self) -> IndexedMessage:
        return IndexedMessage(
            message_ref=MessageRef(account_name="personal", folder_name="INBOX", id=1),
            message_id="<projected@example.com>",
            sender="alice@example.com",
            recipients="bob@example.com",
            cc="",
            subject="Subject",
            body_text="body",
            storage_key="key",
            local_flags=frozenset({MessageFlag.SEEN}),
            base_flags=frozenset({MessageFlag.SEEN}),
            local_status=MessageStatus.ACTIVE,
            received_at=datetime(2026, 4, 10, 10, 0, tzinfo=UTC),
            has_attachments=False,
            uid=7,
        )

    def test_each_projected_field_is_noticed_and_copied(self) -> None:
        import dataclasses

        from pony.mail.storage_indexing import (
            _PROJECTED_FIELDS,
            _projection_matches,
            _with_projection,
        )

        changed: dict[str, object] = {
            "sender": "carol@example.com",
            "recipients": "dave@example.com",
            "cc": "erin@example.com",
            "subject": "Different",
            "body_text": "different body",
            "has_attachments": True,
            "received_at": datetime(2026, 4, 11, 10, 0, tzinfo=UTC),
        }
        self.assertEqual(set(changed), set(_PROJECTED_FIELDS))
        stored = self._row()
        for field, value in changed.items():
            with self.subTest(field=field):
                fresh = dataclasses.replace(stored, **{field: value})
                self.assertFalse(_projection_matches(stored, fresh))
                merged = _with_projection(stored, fresh)
                self.assertEqual(getattr(merged, field), value)
                # Nothing the index owns is taken from the projection.
                self.assertEqual(merged.uid, stored.uid)
                self.assertEqual(merged.local_flags, stored.local_flags)


class _RecordingMbox(MboxMirrorRepository):
    """An mbox mirror that remembers which order its messages were read in."""

    def __init__(self, *, account_name: str, root_dir: Path) -> None:
        super().__init__(account_name=account_name, root_dir=root_dir)
        self.reads: list[str] = []

    def get_message_bytes(
        self,
        *,
        folder: FolderRef,
        storage_key: str,
        message_id: str = "",
    ) -> bytes:
        self.reads.append(storage_key)
        return super().get_message_bytes(
            folder=folder,
            storage_key=storage_key,
            message_id=message_id,
        )


class ReprojectReadsInFileOrderTestCase(unittest.TestCase):
    """A reproject reads an mbox forward, not at random.

    An mbox ``storage_key`` is a position, so ascending key is ascending
    byte offset and reading a whole folder is one forward pass.  Sorting
    the keys as text instead interleaves them -- ``"10"`` lands between
    ``"1"`` and ``"2"`` -- and every message becomes a seek into a file
    that can be several gigabytes.
    """

    def test_reproject_reads_ascending_positions(self) -> None:
        root = TMP_ROOT / "storage-indexing-order" / uuid4().hex
        (root / "mirror").mkdir(parents=True, exist_ok=True)
        (root / "data").mkdir(parents=True, exist_ok=True)
        mirror = _RecordingMbox(account_name="local", root_dir=root / "mirror")
        index = SqliteIndexRepository(database_path=root / "data" / "index.sqlite3")
        index.initialize()
        folder = FolderRef(account_name="local", folder_name="INBOX")

        # Twelve is the smallest count that tells the two orders apart:
        # text order puts "10" and "11" ahead of "2".
        for _ in range(12):
            _ = mirror.store_message(folder=folder, raw_message=sample_message_bytes())
        mirror.flush_writes()
        _ = ingest_account_from_mirror(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
        )

        mirror.reads.clear()
        result = rescan_local_account(
            mirror_repository=mirror,
            index_repository=index,
            account_name="local",
            reproject_existing=True,
            force_reproject=True,
        )

        self.assertEqual(result.reprojected_scanned, 12)
        self.assertEqual(mirror.reads, [str(n) for n in range(12)])


def sample_message_bytes() -> bytes:
    """Create deterministic RFC 5322 fixture bytes."""
    message = EmailMessage()
    message["From"] = "sender@example.com"
    message["To"] = "user@example.com"
    message["Subject"] = "indexed sample"
    message["Date"] = "Fri, 10 Apr 2026 10:00:00 +0000"
    message.set_content("indexed body sample")
    return message.as_bytes()
