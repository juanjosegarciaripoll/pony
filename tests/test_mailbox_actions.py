"""The mailbox actions, exercised without a user interface.

Archive, move, copy, trash, flag changes and folder creation used to be
written out inside ``MainScreen``, so the only way to reach them was to
start a Textual app, drive a Pilot and read the toasts back.  They live
in :mod:`pony.mail.mailbox_actions` now, over the stores, and these tests are
what that buys: the policy that refuses a destructive move and the
bookkeeping that keeps sync honest are checked directly, against real
SQLite and real maildirs.
"""

from __future__ import annotations

import dataclasses
import unittest
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import TYPE_CHECKING
from unittest.mock import Mock

from corpus import plain_text, unthreaded_message
from tui_helpers import (
    make_index,
    make_mirrors,
    make_test_account,
    make_test_config,
    make_tmp_paths,
    seed_message,
)

from pony.mail import mailbox_actions
from pony.mail.domain import (
    AnyAccount,
    AppConfig,
    FolderRef,
    IndexedMessage,
    LocalAccountConfig,
    MessageFlag,
    MessageStatus,
    MirrorConfig,
)
from pony.mail.mailbox_actions import Mailboxes
from pony.scope import SyncScope

if TYPE_CHECKING:
    from pony.paths import AppPaths

INBOX = FolderRef(account_name="acct", folder_name="INBOX")
ARCHIVE = FolderRef(account_name="acct", folder_name="Archive")


def _local_account(paths: AppPaths, name: str = "local") -> LocalAccountConfig:
    mirror_dir = paths.data_dir / "mirrors" / name
    mirror_dir.mkdir(parents=True, exist_ok=True)
    return LocalAccountConfig(
        name=name,
        email_address=f"{name}@example.com",
        mirror=MirrorConfig(path=mirror_dir, format="maildir"),
    )


def _build(
    label: str,
    *,
    accounts: tuple[AnyAccount, ...] | None = None,
    seed: tuple[tuple[FolderRef, bytes], ...] = ((INBOX, plain_text()),),
) -> tuple[Mailboxes, AppConfig]:
    """Real stores, no app: one index, one mirror per account."""
    paths = make_tmp_paths(label)
    if accounts is None:
        accounts = (make_test_account(paths, archive_folder="Archive"),)
    config = make_test_config(accounts=accounts)
    index = make_index(paths)
    mirrors = make_mirrors(config)
    for folder, raw in seed:
        seed_message(
            index=index,
            mirror=mirrors[folder.account_name],
            folder=folder,
            raw=raw,
        )
    return Mailboxes(config=config, index=index, mirrors=mirrors), config


def _rows(mailboxes: Mailboxes, folder: FolderRef) -> list[IndexedMessage]:
    return list(mailboxes.index.list_folder_messages(folder=folder))


def _texts(outcome: object) -> list[str]:
    return [notice.text for notice in outcome.notices]  # type: ignore[attr-defined]


# ----------------------------------------------------------------------
# Flags
# ----------------------------------------------------------------------


def test_add_flag_returns_the_new_row_and_says_what_it_did() -> None:
    """A thing plus an outcome, like every other action that returns one.

    It used to return a bare ``IndexedMessage | None``, so a caller had
    to decide for itself what ``None`` meant and what to say about
    either case -- the only store mutation outside the ``Outcome``
    contract.
    """
    mailboxes, _config = _build("actions-add-flag")
    (message,) = _rows(mailboxes, INBOX)

    flagged = mailbox_actions.add_flag(mailboxes, message, MessageFlag.SEEN)

    assert flagged.message is not None
    assert MessageFlag.SEEN in flagged.message.local_flags
    assert flagged.outcome.changed == 1
    assert flagged.outcome.notices[0].text == "Marked seen."
    stored = mailboxes.index.get_message(message_ref=message.message_ref)
    assert stored is not None
    assert MessageFlag.SEEN in stored.local_flags

    # Already set: nothing written, nothing for a caller to repaint, and
    # an outcome that says which of the two happened.
    again = mailbox_actions.add_flag(mailboxes, flagged.message, MessageFlag.SEEN)
    assert again.message is None
    assert again.outcome.changed == 0
    assert not again.outcome.failed
    assert again.outcome.notices[0].text == "Already seen."


def test_set_flag_counts_only_the_rows_it_changed() -> None:
    mailboxes, _config = _build("actions-set-flag")
    messages = _rows(mailboxes, INBOX)

    added = mailbox_actions.set_flag(
        mailboxes,
        messages,
        MessageFlag.FLAGGED,
        present=True,
    )
    assert added.changed == 1
    assert added.acted

    # The rows handed in are now stale, which is exactly the case a
    # second press produces: the flag is already set, so nothing moves.
    again = mailbox_actions.set_flag(
        mailboxes,
        _rows(mailboxes, INBOX),
        MessageFlag.FLAGGED,
        present=True,
    )
    assert again.changed == 0
    assert not again.acted

    removed = mailbox_actions.set_flag(
        mailboxes,
        _rows(mailboxes, INBOX),
        MessageFlag.FLAGGED,
        present=False,
    )
    assert removed.changed == 1
    (stored,) = _rows(mailboxes, INBOX)
    assert MessageFlag.FLAGGED not in stored.local_flags


def test_toggle_flag_flips_each_row_on_its_own() -> None:
    mailboxes, _config = _build("actions-toggle-flag")
    (message,) = _rows(mailboxes, INBOX)
    mailbox_actions.add_flag(mailboxes, message, MessageFlag.FLAGGED)

    outcome = mailbox_actions.toggle_flag(
        mailboxes,
        _rows(mailboxes, INBOX),
        MessageFlag.FLAGGED,
    )

    assert outcome.changed == 1
    (stored,) = _rows(mailboxes, INBOX)
    assert MessageFlag.FLAGGED not in stored.local_flags


def test_mark_folder_read_reports_a_count_or_says_nothing() -> None:
    mailboxes, _config = _build("actions-mark-read")

    outcome = mailbox_actions.mark_folder_read(mailboxes, INBOX)
    assert outcome.changed == 1
    assert _texts(outcome) == ["Marked 1 message as read."]

    # Nothing left unread: no count, and nothing to say about it.
    quiet = mailbox_actions.mark_folder_read(mailboxes, INBOX)
    assert quiet.changed == 0
    assert quiet.notices == ()


# ----------------------------------------------------------------------
# Trash
# ----------------------------------------------------------------------


TRASH = FolderRef(account_name="acct", folder_name="Trash")


def test_deleting_moves_the_message_into_the_trash_folder() -> None:
    """A deletion is a move, not an expunge.

    This is the whole contract.  `trash_messages` used to mark the row
    ``TRASHED``, which the next sync turned into ``STORE \\Deleted``
    plus ``UID EXPUNGE`` within seconds -- unconfirmed, and with the
    mirror file deleted too, so neither Pony nor the server had the
    message any more.  `docs/synchronization.md` has promised since the
    first commit that nothing is deleted for good "without either
    explicit confirmation or retention expiry", and this is what makes
    that true.
    """
    mailboxes, _config = _build("actions-trash")
    now = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)

    outcome = mailbox_actions.trash_messages(
        mailboxes, _rows(mailboxes, INBOX), INBOX, now=now
    )

    assert outcome.changed == 1
    assert _rows(mailboxes, INBOX) == []
    (stored,) = _rows(mailboxes, TRASH)
    # A pending move, exactly as archiving leaves one: the server still
    # has the message where it was, and the next sync issues UID MOVE.
    assert stored.local_status is MessageStatus.PENDING_MOVE
    assert stored.source_folder == "INBOX"
    assert stored.uid is None
    # Nothing is marked for deletion.
    assert stored.local_status is not MessageStatus.TRASHED
    # And the stamp retention counts from says when it arrived here.
    assert stored.trashed_at == now


def test_the_deleted_message_is_still_in_the_mirror() -> None:
    """The bytes move with the row; they are not unlinked."""
    mailboxes, _config = _build("actions-trash-mirror")
    now = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)

    mailbox_actions.trash_messages(mailboxes, _rows(mailboxes, INBOX), INBOX, now=now)

    (stored,) = _rows(mailboxes, TRASH)
    mirror = mailboxes.mirrors["acct"]
    raw = mirror.get_message_bytes(
        folder=TRASH,
        storage_key=stored.storage_key,
        message_id=stored.message_id,
    )
    assert b"Subject:" in raw


def test_deleting_again_from_inside_the_trash_is_refused_here() -> None:
    """The permanent one is a different function, and it asks first."""
    mailboxes, _config = _build("actions-trash-twice")
    now = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)
    mailbox_actions.trash_messages(mailboxes, _rows(mailboxes, INBOX), INBOX, now=now)

    outcome = mailbox_actions.trash_messages(
        mailboxes, _rows(mailboxes, TRASH), TRASH, now=now
    )

    assert outcome.changed == 0
    assert [notice.text for notice in outcome.notices] == [
        "Already in 'Trash' — deleting from there is permanent, and asks first.",
    ]
    (stored,) = _rows(mailboxes, TRASH)
    assert stored.local_status is not MessageStatus.TRASHED


def test_deleting_is_refused_when_the_trash_folder_is_not_synced() -> None:
    """Stranding it locally is not deleting it.

    A trash folder left out of the folder policy would take the move
    and never push it, so the server would keep the message in the
    inbox for ever while Pony showed it as deleted.
    """
    paths = make_tmp_paths("actions-trash-excluded")
    account = make_test_account(paths)
    account = dataclasses.replace(account, folders=SyncScope(exclude=("Trash",)))
    mailboxes, _config = _build("actions-trash-excluded-2", accounts=(account,))

    outcome = mailbox_actions.trash_messages(
        mailboxes,
        _rows(mailboxes, INBOX),
        INBOX,
        now=datetime(2026, 5, 1, 9, 0, tzinfo=UTC),
    )

    assert outcome.changed == 0
    assert [notice.text for notice in outcome.notices] == [
        "Trash folder 'Trash' is excluded from sync.",
    ]
    assert len(_rows(mailboxes, INBOX)) == 1


def test_the_trash_folder_comes_from_the_account_or_a_default() -> None:
    """`Trash` unless the account names another, never None."""
    paths = make_tmp_paths("actions-trash-name")
    plain = make_test_account(paths)
    named = make_test_account(paths, name="other", trash_folder="Deleted Items")
    config = make_test_config(accounts=(plain, named))

    assert mailbox_actions.trash_folder_name(config, "acct") == "Trash"
    assert mailbox_actions.trash_folder_name(config, "other") == "Deleted Items"
    # An account the config does not know still answers, rather than
    # leaving a caller to expunge for want of a destination.
    assert mailbox_actions.trash_folder_name(config, "absent") == "Trash"


def test_a_named_trash_folder_is_where_the_message_goes() -> None:
    paths = make_tmp_paths("actions-trash-named")
    account = make_test_account(paths, trash_folder="Deleted Items")
    mailboxes, _config = _build("actions-trash-named-2", accounts=(account,))

    mailbox_actions.trash_messages(
        mailboxes,
        _rows(mailboxes, INBOX),
        INBOX,
        now=datetime(2026, 5, 1, 9, 0, tzinfo=UTC),
    )

    target = FolderRef(account_name="acct", folder_name="Deleted Items")
    assert len(_rows(mailboxes, target)) == 1
    assert _rows(mailboxes, TRASH) == []


def test_permanent_deletion_records_when_it_happened_and_keeps_the_first() -> None:
    """``trashed_at`` is what retention and the planner key off."""
    mailboxes, _config = _build("actions-delete")
    first = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)
    second = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)

    outcome = mailbox_actions.delete_messages_permanently(
        mailboxes, _rows(mailboxes, INBOX), now=first
    )

    assert outcome.changed == 1
    (stored,) = _rows(mailboxes, INBOX)
    assert stored.local_status is MessageStatus.TRASHED
    assert stored.trashed_at == first

    mailbox_actions.delete_messages_permanently(
        mailboxes, _rows(mailboxes, INBOX), now=second
    )
    (stored,) = _rows(mailboxes, INBOX)
    assert stored.trashed_at == first


# ----------------------------------------------------------------------
# Archive
# ----------------------------------------------------------------------


def test_archive_moves_to_the_configured_folder() -> None:
    mailboxes, _config = _build("actions-archive")

    outcome = mailbox_actions.archive_messages(
        mailboxes, _rows(mailboxes, INBOX), INBOX
    )

    assert _texts(outcome) == ["Archived to Archive."]
    assert _rows(mailboxes, INBOX) == []
    (stored,) = _rows(mailboxes, ARCHIVE)
    # The row carries where it came from, which is what makes the next
    # sync a UID MOVE rather than an append plus a stray delete.
    assert stored.uid is None
    assert stored.source_folder == "INBOX"


def test_archive_needs_an_imap_account_and_a_configured_folder() -> None:
    paths = make_tmp_paths("actions-archive-local")
    local_folder = FolderRef(account_name="local", folder_name="INBOX")
    mailboxes, _config = _build(
        "actions-archive-local-stores",
        accounts=(_local_account(paths),),
        seed=((local_folder, plain_text()),),
    )

    refusal = mailbox_actions.archive_messages(
        mailboxes,
        _rows(mailboxes, local_folder),
        local_folder,
    )
    assert _texts(refusal) == ["Archive requires an IMAP account."]

    unset = make_test_account(paths, archive_folder=None)
    bare, _config = _build("actions-archive-unset", accounts=(unset,))
    silent = mailbox_actions.archive_messages(bare, _rows(bare, INBOX), INBOX)
    assert _texts(silent) == ["No archive_folder configured for this account."]


def test_archiving_the_archive_folder_does_nothing_quietly() -> None:
    paths = make_tmp_paths("actions-archive-same")
    account = make_test_account(paths, archive_folder="INBOX")
    mailboxes, _config = _build("actions-archive-same-stores", accounts=(account,))

    outcome = mailbox_actions.archive_messages(
        mailboxes, _rows(mailboxes, INBOX), INBOX
    )

    assert outcome.notices == ()
    assert not outcome.acted
    assert len(_rows(mailboxes, INBOX)) == 1


def test_archive_refusals_name_the_archive_folder() -> None:
    """Archiving says "archive", not "move": it is its own verb."""
    paths = make_tmp_paths("actions-archive-policy")
    cases = (
        (
            SyncScope(read_only=("INBOX",)),
            "Cannot archive from read-only folder 'INBOX'.",
        ),
        (
            SyncScope(exclude=("Archive",)),
            "Archive folder 'Archive' is excluded from sync.",
        ),
        (
            SyncScope(read_only=("Archive",)),
            "Archive folder 'Archive' is read-only.",
        ),
    )
    for index, (folders, expected) in enumerate(cases):
        account = dataclasses.replace(
            make_test_account(paths, archive_folder="Archive"),
            folders=folders,
        )
        mailboxes, _config = _build(
            f"actions-archive-policy-{index}",
            accounts=(account,),
        )
        outcome = mailbox_actions.archive_messages(
            mailboxes,
            _rows(mailboxes, INBOX),
            INBOX,
        )
        assert _texts(outcome) == [expected]
        assert len(_rows(mailboxes, INBOX)) == 1


# ----------------------------------------------------------------------
# Move
# ----------------------------------------------------------------------


def test_move_within_an_account_keeps_the_row_and_its_message_id() -> None:
    mailboxes, _config = _build("actions-move-same")
    (before,) = _rows(mailboxes, INBOX)

    outcome = mailbox_actions.move_messages(
        mailboxes,
        [before],
        INBOX,
        ARCHIVE,
    )

    assert _texts(outcome) == ["Moved to Archive."]
    (after,) = _rows(mailboxes, ARCHIVE)
    assert after.message_id == before.message_id
    assert after.uid is None


def test_move_to_the_same_folder_is_a_noop() -> None:
    mailboxes, _config = _build("actions-move-noop")

    outcome = mailbox_actions.move_messages(
        mailboxes,
        _rows(mailboxes, INBOX),
        INBOX,
        INBOX,
    )

    assert outcome.notices == ()
    assert len(_rows(mailboxes, INBOX)) == 1


def test_move_across_accounts_copies_then_retires_the_source() -> None:
    paths = make_tmp_paths("actions-move-cross")
    imap = make_test_account(paths, archive_folder="Archive")
    local = _local_account(paths)
    target = FolderRef(account_name="local", folder_name="INBOX")
    mailboxes, _config = _build(
        "actions-move-cross-stores",
        accounts=(imap, local),
        seed=((INBOX, plain_text()),),
    )
    (before,) = _rows(mailboxes, INBOX)

    outcome = mailbox_actions.move_messages(mailboxes, [before], INBOX, target)

    assert _texts(outcome) == ["Moved to local/INBOX."]
    (landed,) = _rows(mailboxes, target)
    # Distinct accounts are independent identity namespaces, so the
    # Message-ID survives the crossing.
    assert landed.message_id == before.message_id
    # The IMAP source is kept as TRASHED so the next sync expunges it.
    (source_row,) = _rows(mailboxes, INBOX)
    assert source_row.local_status is MessageStatus.TRASHED


def test_move_off_a_local_account_deletes_the_source_outright() -> None:
    paths = make_tmp_paths("actions-move-from-local")
    imap = make_test_account(paths, archive_folder="Archive")
    local = _local_account(paths)
    source = FolderRef(account_name="local", folder_name="INBOX")
    mailboxes, _config = _build(
        "actions-move-from-local-stores",
        accounts=(imap, local),
        seed=((source, plain_text()),),
    )

    outcome = mailbox_actions.move_messages(
        mailboxes,
        _rows(mailboxes, source),
        source,
        INBOX,
    )

    assert outcome.changed == 1
    # No sync will ever relay a deletion for a local account, so the row
    # goes rather than waiting as TRASHED forever.
    assert _rows(mailboxes, source) == []
    assert len(_rows(mailboxes, INBOX)) == 1


def test_move_refuses_a_missing_mirror_and_a_read_only_source() -> None:
    paths = make_tmp_paths("actions-move-refusals")
    account = dataclasses.replace(
        make_test_account(paths, archive_folder="Archive"),
        folders=SyncScope(read_only=("INBOX",)),
    )
    mailboxes, _config = _build("actions-move-refusals-stores", accounts=(account,))
    nowhere = FolderRef(account_name="missing", folder_name="Archive")

    missing = mailbox_actions.move_messages(
        mailboxes,
        _rows(mailboxes, INBOX),
        INBOX,
        nowhere,
    )
    assert _texts(missing) == ["Missing mirror for source or target account."]

    read_only = mailbox_actions.move_messages(
        mailboxes,
        _rows(mailboxes, INBOX),
        INBOX,
        ARCHIVE,
    )
    assert _texts(read_only) == ["Cannot move from read-only folder 'INBOX'."]
    assert len(_rows(mailboxes, INBOX)) == 1


def test_move_reports_a_mirror_that_refuses_the_rename() -> None:
    mailboxes, _config = _build("actions-move-mirror-failure")
    mailboxes.mirrors["acct"].move_message_to_folder = Mock(  # type: ignore[union-attr]
        side_effect=OSError("fictional mirror failure"),
    )

    outcome = mailbox_actions.move_messages(
        mailboxes,
        _rows(mailboxes, INBOX),
        INBOX,
        ARCHIVE,
    )

    assert _texts(outcome) == ["Failed to move message in local mirror."]
    assert not outcome.acted
    # The row stays where it is: a failed mirror write is not a move.
    assert len(_rows(mailboxes, INBOX)) == 1


def test_a_message_something_else_moved_first_says_so() -> None:
    """Two browser tabs, or a window and a sync, racing for one message.

    The mirror answers `KeyError` -- the file is not where the index
    says it is -- and that is not an internal failure: nothing is lost
    and nothing is Pony's fault. It used to read "Failed to move
    message in local mirror", which is also what a full disk says, and
    the two need different answers from the reader.
    """
    mailboxes, _config = _build("actions-move-already-moved")
    (row,) = _rows(mailboxes, INBOX)
    mailboxes.mirrors["acct"].move_message_to_folder = Mock(  # type: ignore[union-attr]
        side_effect=KeyError("message not found: 1234"),
    )

    outcome = mailbox_actions.move_messages(mailboxes, [row], INBOX, ARCHIVE)

    (text,) = _texts(outcome)
    assert "has already moved" in text
    assert row.subject in text
    assert outcome.notices[0].severity == "warning"
    assert not outcome.acted
    assert len(_rows(mailboxes, INBOX)) == 1


# ----------------------------------------------------------------------
# Copy
# ----------------------------------------------------------------------


def test_copy_within_an_account_rewrites_the_message_id() -> None:
    """Otherwise the planner reads the duplicate as a move."""
    mailboxes, _config = _build("actions-copy-same")
    (before,) = _rows(mailboxes, INBOX)

    outcome = mailbox_actions.copy_messages(mailboxes, [before], INBOX, ARCHIVE)

    assert _texts(outcome) == ["Copied to Archive."]
    (copy,) = _rows(mailboxes, ARCHIVE)
    assert copy.message_id != before.message_id
    assert copy.uid is None
    # The original is untouched — that is what makes it a copy.
    assert len(_rows(mailboxes, INBOX)) == 1


def test_copy_across_accounts_keeps_the_message_id() -> None:
    """Distinct accounts are independent identity namespaces."""
    paths = make_tmp_paths("actions-copy-cross")
    imap = make_test_account(paths, archive_folder="Archive")
    local = _local_account(paths)
    target = FolderRef(account_name="local", folder_name="INBOX")
    mailboxes, _config = _build(
        "actions-copy-cross-stores",
        accounts=(imap, local),
        seed=((INBOX, plain_text()),),
    )
    (before,) = _rows(mailboxes, INBOX)

    outcome = mailbox_actions.copy_messages(mailboxes, [before], INBOX, target)

    assert _texts(outcome) == ["Copied to local/INBOX."]
    (landed,) = _rows(mailboxes, target)
    assert landed.message_id == before.message_id


def test_copy_counts_the_messages_it_copied() -> None:
    mailboxes, _config = _build("actions-copy-count")
    seed_message(
        index=mailboxes.index,
        mirror=mailboxes.mirrors["acct"],
        folder=INBOX,
        raw=unthreaded_message(),
    )

    outcome = mailbox_actions.copy_messages(
        mailboxes,
        _rows(mailboxes, INBOX),
        INBOX,
        ARCHIVE,
    )

    assert _texts(outcome) == ["Copied to Archive (2 messages)."]
    assert len(_rows(mailboxes, ARCHIVE)) == 2


def test_copy_reports_unreadable_sources_and_failed_writes() -> None:
    mailboxes, _config = _build("actions-copy-failures")
    messages = _rows(mailboxes, INBOX)
    mirror = mailboxes.mirrors["acct"]
    original_get = mirror.get_message_bytes
    mirror.get_message_bytes = Mock(side_effect=OSError("unreadable"))  # type: ignore[union-attr]

    unreadable = mailbox_actions.copy_messages(mailboxes, messages, INBOX, ARCHIVE)
    assert _texts(unreadable) == [
        f"Could not read source message {messages[0].subject!r}."
    ]

    mirror.get_message_bytes = original_get  # type: ignore[union-attr]
    mirror.store_message = Mock(side_effect=OSError("unwritable"))  # type: ignore[union-attr]
    unwritable = mailbox_actions.copy_messages(mailboxes, messages, INBOX, ARCHIVE)
    assert _texts(unwritable) == ["Failed to write copy to Archive."]

    missing = FolderRef(account_name="missing", folder_name="INBOX")
    assert _texts(
        mailbox_actions.copy_messages(mailboxes, messages, INBOX, missing)
    ) == [
        "Missing mirror for source or target account.",
    ]


# ----------------------------------------------------------------------
# Retiring a message
# ----------------------------------------------------------------------


def test_retire_trashes_a_synced_row_and_deletes_an_unsynced_one() -> None:
    mailboxes, _config = _build("actions-retire")
    (message,) = _rows(mailboxes, INBOX)

    mailbox_actions.retire_message(mailboxes, message, INBOX, expunge_on_server=True)
    (trashed,) = _rows(mailboxes, INBOX)
    assert trashed.local_status is MessageStatus.TRASHED

    mailbox_actions.retire_message(mailboxes, trashed, INBOX, expunge_on_server=False)
    assert _rows(mailboxes, INBOX) == []


def test_retire_survives_a_mirror_that_cannot_delete_and_says_so() -> None:
    """The index row is authoritative; a stray file is the scan's problem.

    But it was a bare `suppress(Exception)` in a function returning
    `None`, so no caller could report it even if it wanted to -- the
    weakest contract in the five action modules. It comes back as a
    notice now, and the two callers in `delivery` pass it on.
    """
    mailboxes, _config = _build("actions-retire-failure")
    (message,) = _rows(mailboxes, INBOX)
    mailboxes.mirrors["acct"].delete_message = Mock(  # type: ignore[union-attr]
        side_effect=OSError("fictional delete failure"),
    )

    left_behind = mailbox_actions.retire_message(
        mailboxes,
        message,
        INBOX,
        expunge_on_server=False,
    )

    assert _rows(mailboxes, INBOX) == []
    assert left_behind is not None
    assert left_behind.severity == "warning"
    assert message.subject in left_behind.text
    assert "still on disk" in left_behind.text
    # And a retirement that went cleanly says nothing at all.
    mailboxes2, _config2 = _build("actions-retire-clean")
    (fine,) = _rows(mailboxes2, INBOX)
    assert (
        mailbox_actions.retire_message(
            mailboxes2,
            fine,
            INBOX,
            expunge_on_server=False,
        )
        is None
    )


# ----------------------------------------------------------------------
# Folders
# ----------------------------------------------------------------------


def test_create_folder_says_whether_a_sync_will_follow() -> None:
    paths = make_tmp_paths("actions-create-folder")
    imap = make_test_account(paths, archive_folder="Archive")
    local = _local_account(paths)
    mailboxes, _config = _build(
        "actions-create-folder-stores",
        accounts=(imap, local),
        seed=((INBOX, plain_text()),),
    )

    on_imap = mailbox_actions.create_folder(mailboxes, "acct", "Receipts")
    assert _texts(on_imap) == [
        "Folder 'Receipts' created locally; run sync to propagate.",
    ]

    # A local account has no server side: the creation is terminal.
    on_local = mailbox_actions.create_folder(mailboxes, "local", "Receipts")
    assert _texts(on_local) == ["Folder 'Receipts' created locally."]


def test_create_folder_refuses_what_sync_would_never_push() -> None:
    paths = make_tmp_paths("actions-create-folder-refusals")
    account = dataclasses.replace(
        make_test_account(paths, archive_folder="Archive"),
        folders=SyncScope(exclude=("Receipts",)),
    )
    mailboxes, _config = _build(
        "actions-create-folder-refusals-stores",
        accounts=(account,),
    )

    excluded = mailbox_actions.create_folder(mailboxes, "acct", "Receipts")
    assert _texts(excluded) == [
        "Folder 'Receipts' is excluded from sync; "
        "it would never be created on the server.",
    ]

    unknown = mailbox_actions.create_folder(mailboxes, "nobody", "Receipts")
    assert _texts(unknown) == ["Unknown account 'nobody'."]

    mailboxes.mirrors["acct"].create_folder = Mock(  # type: ignore[union-attr]
        side_effect=OSError("fictional create failure"),
    )
    broken = mailbox_actions.create_folder(mailboxes, "acct", "Keep")
    assert _texts(broken) == ["Failed to create folder 'Keep'."]


# ----------------------------------------------------------------------
# Policy on its own
# ----------------------------------------------------------------------


def test_resolve_messages_drops_rows_that_have_vanished() -> None:
    """A row raced away by a sync delete is skipped, not an error."""
    mailboxes, _config = _build("actions-resolve")
    (message,) = _rows(mailboxes, INBOX)
    refs = [message.message_ref]

    assert mailbox_actions.resolve_messages(mailboxes, refs) == [message]

    mailboxes.index.delete_message(message_ref=message.message_ref)
    assert mailbox_actions.resolve_messages(mailboxes, refs) == []


def test_check_move_policy_ignores_accounts_with_no_server() -> None:
    paths = make_tmp_paths("actions-policy-local")
    local = _local_account(paths)
    mailboxes, config = _build(
        "actions-policy-local-stores",
        accounts=(local,),
        seed=((FolderRef(account_name="local", folder_name="INBOX"), plain_text()),),
    )
    source = FolderRef(account_name="local", folder_name="INBOX")
    target = FolderRef(account_name="local", folder_name="Keep")

    assert mailbox_actions.check_move_policy(config, source, target) is None
    assert mailboxes.mirror("local") is not None


class CopyFlushesTheTargetMirrorTest(unittest.TestCase):
    """Copying releases the target mirror's handles before it returns.

    `flush_mirror`'s rule is that every path which mutates a mirror and
    then hands control back to the user calls it, and copying did not.
    The bytes are not at risk -- an mbox `store_message` flushes as it
    appends -- but the handle stays open, and on Windows no other
    repository can replace a file this one still holds.
    """

    def test_a_copy_into_an_mbox_leaves_no_handle_open(self) -> None:
        from pony.mail.mailbox_actions import copy_messages
        from pony.mail.storage import MboxMirrorRepository

        paths = make_tmp_paths("copy-flush")
        mirror_dir = paths.data_dir / "mirrors" / "local"
        mirror_dir.mkdir(parents=True, exist_ok=True)
        account = dataclasses.replace(
            _local_account(paths),
            mirror=MirrorConfig(path=mirror_dir, format="mbox"),
        )
        config = make_test_config(accounts=(account,))
        index = make_index(paths)
        mirrors = make_mirrors(config)
        inbox = FolderRef(account_name="local", folder_name="INBOX")
        target = FolderRef(account_name="local", folder_name="Archive")
        seed_message(
            index=index,
            mirror=mirrors["local"],
            folder=inbox,
            raw=plain_text(),
        )
        mirrors["local"].create_folder(account_name="local", folder_name="Archive")
        rows = index.list_folder_messages(folder=inbox)

        outcome = copy_messages(
            Mailboxes(config=config, index=index, mirrors=mirrors),
            rows,
            inbox,
            target,
        )
        self.assertEqual(outcome.changed, 1)

        # A second repository over the same tree, as another process
        # would be: the message is there, and nothing is holding it.
        fresh = MboxMirrorRepository(account_name="local", root_dir=mirror_dir)
        self.assertEqual(len(fresh.list_messages(folder=target)), 1)
        written = mirrors["local"]
        assert isinstance(written, MboxMirrorRepository)
        self.assertEqual(written._open_handles, {})  # noqa: SLF001


def _distinct_message(index: int) -> bytes:
    """One of a series of messages no two of which are identical."""
    message = EmailMessage()
    message["From"] = "sender@example.com"
    message["To"] = "user@example.com"
    message["Subject"] = f"M{index}"
    message["Message-ID"] = f"<m{index}@example.com>"
    message["Date"] = "Fri, 10 Apr 2026 10:00:00 +0000"
    message.set_content(f"body number {index}")
    return message.as_bytes()


class _LocalMboxFixture:
    """A local, mbox-backed account with an INBOX and an Archive.

    The combination the archive on this project's own box uses, and the
    one every gap fixed here showed up on: no IMAP side, so no sync, and
    an mbox mirror, so a deletion is a mark rather than a removal.
    """

    def __init__(self, label: str, *, count: int = 3) -> None:
        from pony.mail.storage import MboxMirrorRepository

        paths = make_tmp_paths(label)
        self.mirror_dir = paths.data_dir / "mirrors" / "local"
        self.mirror_dir.mkdir(parents=True, exist_ok=True)
        account = dataclasses.replace(
            _local_account(paths),
            mirror=MirrorConfig(path=self.mirror_dir, format="mbox"),
        )
        self.config = make_test_config(accounts=(account,))
        self.index = make_index(paths)
        self.mirrors = make_mirrors(self.config)
        self.inbox = FolderRef(account_name="local", folder_name="INBOX")
        self.archive = FolderRef(account_name="local", folder_name="Archive")
        self.mirrors["local"].create_folder(account_name="local", folder_name="Archive")
        for index in range(count):
            seed_message(
                index=self.index,
                mirror=self.mirrors["local"],
                folder=self.inbox,
                raw=_distinct_message(index),
            )
        self.mailboxes = Mailboxes(
            config=self.config, index=self.index, mirrors=self.mirrors
        )
        self._repository = MboxMirrorRepository

    def reread(self, folder: FolderRef) -> tuple[str, ...]:
        """What a later process finds in *folder* on disk."""
        fresh = self._repository(account_name="local", root_dir=self.mirror_dir)
        return fresh.list_messages(folder=folder)


class MoveCommitsTheMirrorOnceTest(unittest.TestCase):
    """`move_messages` has to commit the mirror it mutated.

    It never called `flush_mirror` at all: it relied on the mbox mirror
    flushing inside each individual move, which is a whole rewrite of
    the source file per message -- 5.6 s on a three-gigabyte archive
    folder, so four and a half minutes for fifty.  The mirror defers
    that now, which means this is the call that makes the batch real.
    """

    def test_moving_several_messages_lands_all_of_them_on_disk(self) -> None:
        fixture = _LocalMboxFixture("move-commits", count=3)
        rows = list(fixture.index.list_folder_messages(folder=fixture.inbox))
        self.assertEqual(len(rows), 3)

        outcome = mailbox_actions.move_messages(
            fixture.mailboxes,
            rows,
            fixture.inbox,
            fixture.archive,
        )

        self.assertEqual(outcome.changed, 3)
        # Read back through a second repository, as another process
        # would: the tombstones and the appends are both committed.
        self.assertEqual(fixture.reread(fixture.inbox), ())
        self.assertEqual(len(fixture.reread(fixture.archive)), 3)


class PermanentDeleteOnALocalAccountTest(unittest.TestCase):
    """An account with no IMAP side has no sync to carry a deletion out.

    Marking the row TRASHED was the whole of
    `delete_messages_permanently`, for every account.  On a local one
    that hid the message from every view and left its bytes in the
    mirror for ever: there is no sync to expunge them, and the retention
    sweep that would reap the row runs only inside one.  Which is why a
    deduplication of a local folder freed nothing at all.
    """

    def test_the_row_and_the_mirror_copy_both_go(self) -> None:
        fixture = _LocalMboxFixture("permanent-delete-local", count=3)
        rows = sorted(
            fixture.index.list_folder_messages(folder=fixture.inbox),
            key=lambda row: int(row.storage_key),
        )
        doomed, kept = rows[0], rows[1:]

        outcome = mailbox_actions.delete_messages_permanently(
            fixture.mailboxes,
            [doomed],
            now=datetime.now(tz=UTC),
        )

        self.assertEqual(outcome.changed, 1)
        # Gone from the index, not hidden in it.
        self.assertIsNone(
            fixture.index.get_message(message_ref=doomed.message_ref),
        )
        self.assertEqual(
            {
                row.message_ref.id
                for row in fixture.index.list_folder_messages(folder=fixture.inbox)
            },
            {row.message_ref.id for row in kept},
        )
        # And gone from the mirror, as a later process reads it.
        self.assertEqual(
            set(fixture.reread(fixture.inbox)),
            {row.storage_key for row in kept},
        )

    def test_the_other_keys_do_not_move(self) -> None:
        """A key is an ordinal, so a deletion must stay a mark.

        `compact_folder` is the one thing allowed to renumber, and it
        reports the mapping; a deletion that renumbered would shift
        every key after it under rows written long ago.
        """
        fixture = _LocalMboxFixture("permanent-delete-ordinals", count=4)
        rows = sorted(
            fixture.index.list_folder_messages(folder=fixture.inbox),
            key=lambda row: int(row.storage_key),
        )

        mailbox_actions.delete_messages_permanently(
            fixture.mailboxes,
            [rows[1]],
            now=datetime.now(tz=UTC),
        )

        self.assertEqual(fixture.reread(fixture.inbox), ("0", "2", "3"))

    def test_a_local_account_with_no_mirror_deletes_nothing(self) -> None:
        """Dropping the row alone would orphan the bytes under it."""
        fixture = _LocalMboxFixture("permanent-delete-no-mirror", count=1)
        (row,) = fixture.index.list_folder_messages(folder=fixture.inbox)

        outcome = mailbox_actions.delete_messages_permanently(
            Mailboxes(config=fixture.config, index=fixture.index, mirrors={}),
            [row],
            now=datetime.now(tz=UTC),
        )

        self.assertEqual(outcome.changed, 0)
        self.assertIsNotNone(fixture.index.get_message(message_ref=row.message_ref))
        self.assertIn("No mirror for account", _texts(outcome)[0])

    def test_an_imap_account_still_only_marks_the_row(self) -> None:
        """Sync is what expunges there, and it needs the row to find."""
        mailboxes, _config = _build("permanent-delete-imap")
        (message,) = _rows(mailboxes, INBOX)

        outcome = mailbox_actions.delete_messages_permanently(
            mailboxes,
            [message],
            now=datetime.now(tz=UTC),
        )

        self.assertEqual(outcome.changed, 1)
        stored = mailboxes.index.get_message(message_ref=message.message_ref)
        assert stored is not None
        self.assertEqual(stored.local_status, MessageStatus.TRASHED)
        self.assertIsNotNone(stored.trashed_at)
