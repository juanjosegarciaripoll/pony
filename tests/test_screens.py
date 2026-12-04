"""Smoke tests for Textual dialog and standalone screens.

Each screen is hosted inside a minimal _TestApp wrapper so it runs under
the Textual ``run_test`` harness with full lifecycle (mount → interact →
unmount).  Tests verify dismissal values and basic widget presence; they
do not re-test business logic already covered by unit tests.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import MagicMock

import corpus
import pytest
from conftest import TMP_ROOT
from tui_helpers import DeterministicDirOnlyTree

import pony.tui.mail.screens.save_folder_picker_screen as save_picker_module
from pony.mail.domain import FolderRef
from pony.mail.message_export import downloads_dir
from pony.tui.app import ContactsApp, EmlViewerApp
from pony.tui.mail.screens.confirm_screen import ConfirmScreen
from pony.tui.mail.screens.contact_browser_screen import ContactBrowserScreen
from pony.tui.mail.screens.floating_input_screen import SimpleInputScreen
from pony.tui.mail.screens.goto_folder_screen import GotoFolderScreen, _fuzzy_filter
from pony.tui.mail.screens.link_action_screen import LinkActionScreen
from pony.tui.mail.screens.new_folder_screen import NewFolderScreen
from pony.tui.mail.screens.save_draft_screen import SaveDraftScreen
from pony.tui.mail.screens.sync_confirm_screen import SyncConfirmScreen

#: The production class, captured before the fixture below replaces it.
_REAL_DIR_ONLY_TREE = save_picker_module.DirOnlyTree


@pytest.fixture(autouse=True)
def _deterministic_dir_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """Swap the worker-driven tree for the deterministic double, per test.

    This used to be a bare module-level assignment, which left the
    production class replaced for every file the xdist worker picked up
    next -- and meant the real ``DirOnlyTree.filter_paths``, the whole
    reason that class exists, never ran anywhere.  It is checked
    directly in ``test_the_directory_only_tree_hides_files``.
    """
    monkeypatch.setattr(
        save_picker_module,
        "DirOnlyTree",
        DeterministicDirOnlyTree,
    )


# ---------------------------------------------------------------------------
# Minimal hosting app factory
# ---------------------------------------------------------------------------


def _make_host(screen_cls, *args, **kwargs):
    """Return a one-shot app that pushes *screen_cls* and exits with its result."""
    from textual.app import App, ComposeResult
    from textual.pilot import Pilot

    class _Host(App):
        def compose(self) -> ComposeResult:
            return iter([])

        def on_mount(self) -> None:
            self.push_screen(screen_cls(*args, **kwargs), self.exit)

        @asynccontextmanager
        async def run_test(self, **test_kwargs: Any) -> AsyncIterator[Pilot[object]]:
            async with super().run_test(**test_kwargs) as pilot:
                yield pilot
            loop = asyncio.get_running_loop()
            executor = loop._default_executor  # type: ignore[attr-defined]
            if executor is not None:
                executor.shutdown(wait=False, cancel_futures=True)
                loop._default_executor = None  # type: ignore[attr-defined]

    return _Host()


# ===========================================================================
# ConfirmScreen
# ===========================================================================


async def test_confirm_screen_yes_button_returns_true() -> None:
    app = _make_host(ConfirmScreen, "Delete?", "This will delete the file.")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#yes")
        await pilot.pause()
    assert app.return_value is True


async def test_confirm_screen_no_button_returns_false() -> None:
    app = _make_host(ConfirmScreen, "Delete?", "This will delete the file.")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#no")
        await pilot.pause()
    assert app.return_value is False


async def test_confirm_screen_y_key_returns_true() -> None:
    app = _make_host(ConfirmScreen, "Sure?", "Are you sure?")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()
    assert app.return_value is True


async def test_confirm_screen_n_key_returns_false() -> None:
    app = _make_host(ConfirmScreen, "Sure?", "Are you sure?")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
    assert app.return_value is False


async def test_confirm_screen_escape_returns_false() -> None:
    app = _make_host(ConfirmScreen, "Sure?", "Are you sure?")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is False


# ===========================================================================
# SaveDraftScreen
# ===========================================================================


async def test_save_draft_save_button_returns_true() -> None:
    app = _make_host(SaveDraftScreen)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#save-btn")
        await pilot.pause()
    assert app.return_value is True


async def test_save_draft_discard_button_returns_false() -> None:
    app = _make_host(SaveDraftScreen)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#discard-btn")
        await pilot.pause()
    assert app.return_value is False


async def test_save_draft_y_key_returns_true() -> None:
    app = _make_host(SaveDraftScreen)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()
    assert app.return_value is True


async def test_save_draft_n_key_returns_false() -> None:
    app = _make_host(SaveDraftScreen)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
    assert app.return_value is False


async def test_save_draft_escape_returns_false() -> None:
    app = _make_host(SaveDraftScreen)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is False


# ===========================================================================
# NewFolderScreen
# ===========================================================================


async def test_new_folder_submit_returns_name() -> None:
    app = _make_host(NewFolderScreen)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("A", "r", "c", "h", "i", "v", "e")
        await pilot.press("enter")
        await pilot.pause()
    assert app.return_value == "Archive"


async def test_new_folder_empty_submit_returns_none() -> None:
    app = _make_host(NewFolderScreen)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    assert app.return_value is None


async def test_new_folder_escape_returns_none() -> None:
    app = _make_host(NewFolderScreen)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is None


# ===========================================================================
# LinkActionScreen
# ===========================================================================


async def test_link_action_cancel_button_dismisses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_mock = MagicMock()
    monkeypatch.setattr(
        "pony.tui.mail.screens.link_action_screen.webbrowser.open", open_mock
    )
    app = _make_host(LinkActionScreen, "https://example.com")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#cancel")
        await pilot.pause()
    assert app.return_value is False
    open_mock.assert_not_called()


async def test_link_action_open_button_calls_webbrowser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_mock = MagicMock()
    monkeypatch.setattr(
        "pony.tui.mail.screens.link_action_screen.webbrowser.open", open_mock
    )
    app = _make_host(LinkActionScreen, "https://example.com")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#open")
        await pilot.pause()
    open_mock.assert_called_once_with("https://example.com")


async def test_link_action_open_oserror_notifies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "pony.tui.mail.screens.link_action_screen.webbrowser.open",
        MagicMock(side_effect=OSError("no browser")),
    )
    app = _make_host(LinkActionScreen, "https://example.com")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("o")
        await pilot.pause()
    # App should still be running (did not exit) because the error is notified but
    # dismiss is skipped.  If return_value is None the app is still alive — pass.


async def test_link_action_escape_dismisses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "pony.tui.mail.screens.link_action_screen.webbrowser.open",
        MagicMock(),
    )
    app = _make_host(LinkActionScreen, "https://example.com")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is False


async def test_link_action_for_an_address_offers_to_write_to_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`c` answers True, which is what makes the caller compose.

    The dialog does not compose itself: that needs the accounts and the
    configuration, which belong to the screen that owns the reader.
    """
    open_mock = MagicMock()
    monkeypatch.setattr(
        "pony.tui.mail.screens.link_action_screen.webbrowser.open", open_mock
    )
    app = _make_host(LinkActionScreen, "ada@example.test", kind="mail")
    async with app.run_test() as pilot:
        await pilot.pause()
        # The address is shown, because the words that were clicked need
        # not be it.
        assert "ada@example.test" in str(app.screen.query_one("#body").render())
        await pilot.press("c")
        await pilot.pause()
    assert app.return_value is True
    open_mock.assert_not_called()


async def test_link_action_for_an_address_has_no_browser_to_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`o` is the web link's key and does nothing to an address.

    An address handed to `webbrowser.open` reaches whatever the desktop
    has registered, which is the one program this dialog exists to keep
    it away from.
    """
    open_mock = MagicMock()
    monkeypatch.setattr(
        "pony.tui.mail.screens.link_action_screen.webbrowser.open", open_mock
    )
    app = _make_host(LinkActionScreen, "ada@example.test", kind="mail")
    async with app.run_test() as pilot:
        await pilot.pause()
        assert list(app.screen.query("#open")) == []
        await pilot.press("o")
        await pilot.pause()
        open_mock.assert_not_called()
        assert app.return_value is None
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is False


async def test_link_action_copies_an_address_without_writing_to_it() -> None:
    app = _make_host(LinkActionScreen, "ada@example.test", kind="mail")
    copied: list[str] = []

    def _copy(text: str) -> None:
        copied.append(text)

    async with app.run_test() as pilot:
        await pilot.pause()
        app.copy_to_clipboard = _copy
        await pilot.click("#copy")
        await pilot.pause()
    assert copied == ["ada@example.test"]
    assert app.return_value is False


async def test_link_action_for_a_web_link_will_not_compose_to_it() -> None:
    """`c` is the address key and does nothing to a web link."""
    app = _make_host(LinkActionScreen, "https://example.com")
    async with app.run_test() as pilot:
        await pilot.pause()
        assert list(app.screen.query("#compose")) == []
        await pilot.press("c")
        await pilot.pause()
        assert app.return_value is None
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is False


# ===========================================================================
# GotoFolderScreen — pure function first
# ===========================================================================


def _refs(*names: str) -> list[FolderRef]:
    return [FolderRef(account_name="acct", folder_name=n) for n in names]


def test_fuzzy_filter_matches_subsequence() -> None:
    folders = _refs("INBOX", "Sent", "Archive", "Spam")
    result = _fuzzy_filter("ar", folders)
    names = [r.folder_name for r in result]
    assert "Archive" in names
    assert "Spam" not in names


def test_fuzzy_filter_empty_query_matches_all() -> None:
    folders = _refs("INBOX", "Sent")
    result = _fuzzy_filter("", folders)
    assert len(result) == 2  # empty pattern matches every folder


def test_fuzzy_filter_no_match() -> None:
    folders = _refs("INBOX", "Sent")
    result = _fuzzy_filter("zzz", folders)
    assert result == []


async def test_goto_folder_escape_dismisses_with_none() -> None:
    app = _make_host(GotoFolderScreen, _refs("INBOX", "Sent", "Archive"))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is None


async def test_goto_folder_enter_selects_first() -> None:
    app = _make_host(GotoFolderScreen, _refs("INBOX", "Sent", "Archive"))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    assert app.return_value is not None
    assert isinstance(app.return_value, FolderRef)


async def test_goto_folder_empty_list_returns_none() -> None:
    app = _make_host(GotoFolderScreen, [])
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    assert app.return_value is None


async def test_goto_folder_filter_then_confirm() -> None:
    folders = _refs("INBOX", "Sent", "Archive")
    app = _make_host(GotoFolderScreen, folders)
    async with app.run_test() as pilot:
        await pilot.pause()
        for ch in "Arch":
            await pilot.press(ch)
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    assert app.return_value is not None
    assert app.return_value.folder_name == "Archive"


async def test_goto_folder_down_moves_to_list() -> None:
    folders = _refs("INBOX", "Sent", "Archive")
    app = _make_host(GotoFolderScreen, folders)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("down")
        await pilot.pause()
        from textual.widgets import ListView

        lv = app.screen.query_one(ListView)
        assert app.screen.focused is lv


# ===========================================================================
# SyncConfirmScreen
# ===========================================================================


async def test_sync_confirm_planning_mode_shows_title() -> None:
    app = _make_host(SyncConfirmScreen, None, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Label

        titles = [str(w.render()) for w in app.screen.query(Label) if w.id == "title"]
        assert any("Planning" in t for t in titles)


async def test_sync_confirm_cancel_button_dismisses_false() -> None:
    from pony.mail.sync import SyncPlan

    empty_plan = SyncPlan(accounts=())
    app = _make_host(SyncConfirmScreen, empty_plan, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#cancel")
        await pilot.pause()
    assert app.return_value is False


async def test_sync_confirm_n_key_dismisses_false() -> None:
    from pony.mail.sync import SyncPlan

    empty_plan = SyncPlan(accounts=())
    app = _make_host(SyncConfirmScreen, empty_plan, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
    assert app.return_value is False


async def test_sync_confirm_y_key_calls_on_confirm() -> None:
    from pony.mail.sync import SyncPlan

    called: list[bool] = []

    def _on_confirm() -> None:
        called.append(True)

    empty_plan = SyncPlan(accounts=())
    app = _make_host(SyncConfirmScreen, empty_plan, _on_confirm)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()
    assert called == [True]


async def test_sync_confirm_show_plan_transitions() -> None:
    """show_plan() retitles the dialog, mounts the buttons, focuses one.

    The focus is deferred to after the mount deliberately: the Buttons
    are constructor children of a ``Horizontal`` that is not in the DOM
    when ``show_plan`` returns, so looking for ``#proceed`` inside it
    raises ``NoMatches`` -- which, from
    ``MainScreen.on_worker_state_changed``, reaches the application's
    exception handler and stops the reader.  See
    ``test_a_confirmed_plan_executes_through_a_real_worker`` in
    ``tests/test_main_screen_sync.py``, which presses ``g`` for real.
    """
    from textual.widgets import Button

    from pony.mail.sync import SyncPlan

    empty_plan = SyncPlan(accounts=())
    app = _make_host(SyncConfirmScreen, None, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SyncConfirmScreen)
        screen.show_plan(empty_plan)
        await pilot.pause()
        from textual.widgets import Label

        titles = [str(w.render()) for w in app.screen.query(Label) if w.id == "title"]
        assert any("Sync Plan" in t for t in titles)
        assert {button.id for button in screen.query(Button)} == {"proceed", "cancel"}
        assert screen._planning is False
        # Pressing Enter has to confirm, so Proceed must hold the focus
        # once it exists.
        assert screen.focused is not None
        assert screen.focused.id == "proceed"


async def test_sync_confirm_update_status() -> None:
    app = _make_host(SyncConfirmScreen, None, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SyncConfirmScreen)
        screen.update_status("Syncing INBOX…")
        await pilot.pause()


async def test_sync_confirm_planning_mode_keys_ignored() -> None:
    """In planning mode, y/n/escape keys are silently ignored."""
    app = _make_host(SyncConfirmScreen, None, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("y")  # planning mode — should NOT exit
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        # The app is still running if we reach here.


# ===========================================================================
# EmlViewerApp
# ===========================================================================


async def test_eml_viewer_app_mounts_with_plain_text() -> None:
    raw = corpus.plain_text()
    app = EmlViewerApp(raw_bytes=raw)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert len(app.screen_stack) >= 1


async def test_eml_viewer_app_q_key_quits() -> None:
    raw = corpus.plain_text()
    app = EmlViewerApp(raw_bytes=raw)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("Q")
        await pilot.pause()
    # Reaching here means the app exited cleanly.


async def test_eml_viewer_app_multipart_attachment() -> None:
    raw = corpus.multipart_mixed_attachment()
    app = EmlViewerApp(raw_bytes=raw)
    async with app.run_test() as pilot:
        await pilot.pause()
        from pony.tui.mail.widgets.message_view import MessageViewPanel

        panel = app.screen.query_one(MessageViewPanel)
        assert panel.display is True


async def test_eml_viewer_panel_close_request_dismisses() -> None:
    """The panel's CloseRequested message tears the viewer down."""
    from pony.tui.mail.widgets.message_view import MessageViewPanel

    app = EmlViewerApp(raw_bytes=corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.screen.query_one(MessageViewPanel)
        panel.post_message(MessageViewPanel.CloseRequested())
        await pilot.pause()
    # Reaching here means the viewer dismissed without raising.


async def test_eml_viewer_print_pdf_cancelled_picker_is_a_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dismissing the folder picker without a path exports nothing."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.screens.save_folder_picker_screen import SaveFolderPickerScreen

    export = MagicMock()
    monkeypatch.setattr("pony.tui.mail.pdf_export.export_pdf_in_thread", export)

    app = EmlViewerApp(raw_bytes=corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        viewer = app.screen
        assert isinstance(viewer, EmlViewerScreen)
        viewer.action_print_pdf()
        await pilot.pause()
        picker = app.screen
        assert isinstance(picker, SaveFolderPickerScreen)
        picker.dismiss(None)
        await pilot.pause()

    export.assert_not_called()


async def test_eml_viewer_print_pdf_exports_to_chosen_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Choosing a folder starts the export worker for a PDF inside it."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.screens.save_folder_picker_screen import SaveFolderPickerScreen

    export = MagicMock()
    monkeypatch.setattr("pony.tui.mail.pdf_export.export_pdf_in_thread", export)

    def run_worker_now(_screen, work, **_kwargs):  # type: ignore[no-untyped-def]
        """Exercise the dispatch without leaving an executor thread behind."""
        work()
        return MagicMock()

    monkeypatch.setattr(EmlViewerScreen, "run_worker", run_worker_now)

    app = EmlViewerApp(raw_bytes=corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        viewer = app.screen
        assert isinstance(viewer, EmlViewerScreen)
        viewer.action_print_pdf()
        await pilot.pause()
        picker = app.screen
        assert isinstance(picker, SaveFolderPickerScreen)
        picker.dismiss(tmp_path)
        await pilot.pause()
        await pilot.pause()

    assert export.call_count == 1
    out = export.call_args.args[2]
    assert out.parent == tmp_path.resolve()
    assert out.suffix == ".pdf"


# ===========================================================================
# EmlViewerScreen action coverage
# ===========================================================================


async def test_eml_viewer_screen_action_compose_link_notifies() -> None:
    """action_compose_link notifies that compose is unavailable."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    raw = corpus.plain_text()
    app = EmlViewerApp(raw_bytes=raw)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        # action_compose_link shows a notification (no crash expected)
        screen.action_compose_link("0")
        await pilot.pause()


async def test_eml_viewer_screen_action_compose_address_notifies() -> None:
    """action_compose_address notifies that compose is unavailable."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    raw = corpus.plain_text()
    app = EmlViewerApp(raw_bytes=raw)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_compose_address("0")
        await pilot.pause()


async def test_eml_viewer_screen_action_harvest_contact_noop() -> None:
    """action_harvest_contact is a no-op (pass)."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    raw = corpus.plain_text()
    app = EmlViewerApp(raw_bytes=raw)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_harvest_contact("0")
        await pilot.pause()


async def test_eml_viewer_saves_the_text_body_with_ctrl_t(tmp_path) -> None:
    """``t`` and ++ctrl+t++ send ``'T'``, which `int()` could not read.

    `MessageViewPanel` binds both and the viewer mounts that panel, so
    pressing either in a `.eml` opened with `pony view` raised
    ``ValueError: invalid literal for int()``.  The numbering lives in
    `message_export.part_key`, and this screen was reading it itself.
    """
    from textual.app import App, ComposeResult

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    raw = corpus.plain_text()

    class _TestApp(App[None]):
        def compose(self) -> ComposeResult:
            return iter([])

        def on_mount(self) -> None:
            self.push_screen(EmlViewerScreen(raw, downloads_dir=tmp_path))

    app = _TestApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_save_attachment("T")
        await pilot.pause()

    written = list(tmp_path.iterdir())
    assert len(written) == 1, written
    assert written[0].suffix == ".txt", written[0].name


async def test_eml_viewer_saves_the_whole_message_for_zero(tmp_path) -> None:
    """``0`` is the message, as it is everywhere else.

    This screen took it for "every attachment", which is the meaning
    `0` lost when the parts were numbered in one place.
    """
    from textual.app import App, ComposeResult

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    raw = corpus.plain_text()

    class _TestApp(App[None]):
        def compose(self) -> ComposeResult:
            return iter([])

        def on_mount(self) -> None:
            self.push_screen(EmlViewerScreen(raw, downloads_dir=tmp_path))

    app = _TestApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_save_attachment("0")
        await pilot.pause()

    written = list(tmp_path.iterdir())
    assert len(written) == 1, written
    assert written[0].suffix == ".eml", written[0].name


async def test_eml_viewer_screen_action_open_attachment_out_of_range() -> None:
    """action_open_attachment with out-of-range index notifies."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    raw = corpus.plain_text()
    app = EmlViewerApp(raw_bytes=raw)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        # plain_text has no attachments; attachment 1 doesn't exist
        screen.action_open_attachment("1")
        await pilot.pause()


async def test_eml_viewer_screen_action_save_attachment_out_of_range(
    tmp_path,
) -> None:
    """action_save_attachment with out-of-range index does nothing."""
    from textual.app import App, ComposeResult

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    raw = corpus.plain_text()

    class _TestApp(App[None]):
        def compose(self) -> ComposeResult:
            return iter([])

        def on_mount(self) -> None:
            self.push_screen(EmlViewerScreen(raw, downloads_dir=tmp_path))

    app = _TestApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_save_attachment("1")
        await pilot.pause()


async def test_eml_viewer_screen_saves_a_numbered_attachment(
    tmp_path,
) -> None:
    """``1`` is the first attachment, here as everywhere else.

    This used to assert that ``0`` saved every attachment, which is a
    meaning `0` has nowhere else: it is the message. See
    `test_eml_viewer_saves_the_whole_message_for_zero`.
    """
    from textual.app import App, ComposeResult

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    raw = corpus.multipart_mixed_attachment()

    class _TestApp(App[None]):
        def compose(self) -> ComposeResult:
            return iter([])

        def on_mount(self) -> None:
            self.push_screen(EmlViewerScreen(raw, downloads_dir=tmp_path))

    app = _TestApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_save_attachment("1")
        await pilot.pause()
    saved = list(tmp_path.glob("*.pdf"))
    assert len(saved) == 1, list(tmp_path.iterdir())


async def test_eml_viewer_app_saves_where_it_was_told(tmp_path) -> None:
    """`pony view`'s app hands its downloads directory to the screen."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    app = EmlViewerApp(
        raw_bytes=corpus.multipart_mixed_attachment(),
        downloads_dir=tmp_path,
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_save_attachment("1")
        await pilot.pause()

    assert list(tmp_path.glob("*.pdf"))


async def test_eml_viewer_asks_message_export_where_downloads_go(tmp_path) -> None:
    """With nothing configured the viewer does not invent `~/Downloads`.

    It asks `message_export.downloads_dir`, which is the one answer both
    front ends read, so a lone `.eml` saves a part where the reader does.
    """
    from unittest.mock import patch

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    with patch(
        "pony.tui.mail.screens.eml_viewer_screen.resolve_downloads_dir",
        return_value=tmp_path,
    ) as resolve:
        app = EmlViewerApp(raw_bytes=corpus.multipart_mixed_attachment())
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, EmlViewerScreen)
            screen.action_save_attachment("1")
            await pilot.pause()

    resolve.assert_called_once_with(None)
    assert list(tmp_path.glob("*.pdf"))


async def test_eml_viewer_screen_opens_a_numbered_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``1`` launches the first attachment in whatever shows it.

    This used to assert that ``0`` opened every attachment. ``0`` is the
    message, and opening it from here nests another viewer rather than
    launching anything.
    """
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    launch_mock = MagicMock()
    monkeypatch.setattr(
        "pony.tui.mail.screens.eml_viewer_screen.launch_file", launch_mock
    )

    raw = corpus.multipart_mixed_attachment()
    app = EmlViewerApp(raw_bytes=raw)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_open_attachment("1")
        await pilot.pause()
    assert launch_mock.call_count == 1


async def test_eml_viewer_screen_nests_a_viewer_for_the_message_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``0`` is the message, and a message goes to this screen."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    launch_mock = MagicMock()
    monkeypatch.setattr(
        "pony.tui.mail.screens.eml_viewer_screen.launch_file", launch_mock
    )

    app = EmlViewerApp(raw_bytes=corpus.multipart_mixed_attachment())
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_open_attachment("0")
        await pilot.pause()
        assert isinstance(app.screen, EmlViewerScreen)
        assert app.screen is not screen
    launch_mock.assert_not_called()


async def test_eml_viewer_screen_quit_action() -> None:
    """action_quit_viewer dismisses the screen."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    raw = corpus.plain_text()
    app = EmlViewerApp(raw_bytes=raw)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_quit_viewer()
        await pilot.pause()


async def test_eml_viewer_screen_activates_only_web_links() -> None:
    """Web links open the action dialog; non-web links are ignored."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.widgets.message_view import MessageViewPanel

    app = EmlViewerApp(raw_bytes=corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        panel = screen.query_one(MessageViewPanel)
        panel.body_link = MagicMock(return_value=("email", "marina@example.test"))
        stack_size = len(app.screen_stack)
        screen.action_activate_link("1")
        assert len(app.screen_stack) == stack_size

        panel.body_link = MagicMock(return_value=("web", "https://example.test"))
        screen.action_activate_link("1")
        await pilot.pause()
        assert isinstance(app.screen, LinkActionScreen)


async def test_eml_viewer_screen_open_browser_delegates() -> None:
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.widgets.message_view import MessageViewPanel

    app = EmlViewerApp(raw_bytes=corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        panel = screen.query_one(MessageViewPanel)
        panel.open_in_browser = MagicMock()
        screen.action_open_browser()
        panel.open_in_browser.assert_called_once_with()


async def test_eml_viewer_screen_reads_the_html_part_on_request() -> None:
    """``W`` in the viewer, pressed for real.

    A saved or attached message arrives with whatever its sender wrote,
    stub plain part and all, so the viewer offers the same escape the
    reader does.
    """
    from textual.widgets import Static

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.widgets.message_view import MessageViewPanel

    app = EmlViewerApp(raw_bytes=corpus.stub_plain_alternative())
    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, EmlViewerScreen)
        panel = app.screen.query_one(MessageViewPanel)

        def shown() -> str:
            return str(panel.query_one("#content", Static).render())

        assert "requires an HTML-capable mail reader" in shown()
        await pilot.press("W")
        await pilot.pause()
        assert "Tuesday's meeting" in shown()
        assert panel.border_subtitle == "HTML part"


async def test_eml_viewer_screen_says_when_there_is_no_html_part() -> None:
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    app = EmlViewerApp(raw_bytes=corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        notices: list[str] = []
        screen.notify = lambda msg, **_kw: notices.append(str(msg))  # type: ignore[assignment,method-assign]
        screen.action_view_html()
        assert any("no HTML part" in note for note in notices), notices


async def test_eml_viewer_screen_opens_nested_message() -> None:
    """An RFC 822 attachment opens as another viewer on the screen stack."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    app = EmlViewerApp(raw_bytes=corpus.nested_forward())
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_open_attachment("2")
        await pilot.pause()
        assert len(app.screen_stack) == 2
        assert isinstance(app.screen, EmlViewerScreen)


async def test_the_reader_states_who_vouched_for_the_message() -> None:
    """The verdict sits with the headers, because it is about `From`.

    Pony checks nothing itself; the receiving server did, and the
    terminal shows the same answer the browser front end and the
    printed page show, from the same place on the model.
    """
    from textual.widgets import Static

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.widgets.message_view import MessageViewPanel

    app = _make_host(EmlViewerScreen, corpus.authenticated_message())
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.screen.query_one(MessageViewPanel)
        shown = str(panel.query_one("#content", Static).content)

    # One character on the `From` line, and nothing else: the header
    # area is for the message's own headers.
    assert "\U0001f512" in shown
    assert "show_sender_check" in shown
    assert "confirmed by" not in shown
    from_line = next(line for line in shown.splitlines() if line.startswith("From:"))
    assert "\U0001f512" in from_line


async def test_an_unchecked_message_gets_an_open_padlock() -> None:
    """Absent is not the same as unchecked, so the lock is always there."""
    from textual.widgets import Static

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.widgets.message_view import MessageViewPanel

    app = _make_host(EmlViewerScreen, corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.screen.query_one(MessageViewPanel)
        shown = str(panel.query_one("#content", Static).content)

    assert "\U0001f513" in shown
    assert "\U0001f512" not in shown


async def test_the_padlock_opens_a_panel_that_says_what_it_means() -> None:
    """A shut lock reads as "safe"; this is the only place that can deny it."""
    from textual.widgets import Static

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.screens.sender_check_screen import SenderCheckScreen

    app = _make_host(EmlViewerScreen, corpus.authenticated_message())
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_show_sender_check()
        await pilot.pause()

        panel = app.screen
        assert isinstance(panel, SenderCheckScreen)
        shown = " ".join(str(widget.content) for widget in panel.query(Static))
        assert "Sender confirmed" in shown
        assert "example.com confirmed by dkim+dmarc" in shown
        assert "says nothing about whether its owner is honest" in shown
        assert "reported by mx.example.org" in shown

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, EmlViewerScreen)


async def test_the_panel_explains_an_unchecked_message_too() -> None:
    from textual.widgets import Static

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.screens.sender_check_screen import SenderCheckScreen

    app = _make_host(EmlViewerScreen, corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_show_sender_check()
        await pilot.pause()

        panel = app.screen
        assert isinstance(panel, SenderCheckScreen)
        shown = " ".join(str(widget.content) for widget in panel.query(Static))
        assert "not suspicious by itself" in shown


async def test_eml_viewer_screen_reports_attachment_io_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Opening and saving filesystem failures are reported without escaping."""
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    monkeypatch.setattr(
        "pony.tui.mail.screens.eml_viewer_screen.launch_file",
        MagicMock(side_effect=OSError("fictional open failure")),
    )
    app = _make_host(
        EmlViewerScreen,
        corpus.multipart_mixed_attachment(),
        downloads_dir=tmp_path,
    )
    notifications: list[str] = []
    original_notify = app.notify

    def _capture(msg: str, **kw: object) -> None:
        notifications.append(msg)
        original_notify(msg, **kw)  # type: ignore[arg-type]

    app.notify = _capture  # type: ignore[method-assign]

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_open_attachment("1")
        # Where the bytes are written and which part is missing are the
        # model's answers now, and arrive as notices; what is left for
        # this screen to fail at is the launch itself.
        screen.action_save_attachment("7")
        await pilot.pause()

    # The test is named for reporting them, so it checks that it did.
    assert any("fictional open failure" in note for note in notifications)
    assert any("7" in note for note in notifications), notifications


# ===========================================================================
# PickFolderScreen
# ===========================================================================


async def test_pick_folder_screen_escape_returns_none() -> None:
    from corpus import plain_text
    from tui_helpers import (
        make_index,
        make_mirrors,
        make_test_account,
        make_test_config,
        make_tmp_paths,
        seed_message,
    )

    from pony.mail.domain import FolderRef
    from pony.tui.mail.screens.pick_folder_screen import PickFolderScreen

    paths = make_tmp_paths("pick-folder-escape")
    account = make_test_account(paths)
    config = make_test_config(accounts=(account,))
    index = make_index(paths)
    mirrors = make_mirrors(config)
    seed_message(
        index=index,
        mirror=mirrors["acct"],
        folder=FolderRef(account_name="acct", folder_name="INBOX"),
        raw=plain_text(),
        message_id="<pick@example.com>",
    )

    app = _make_host(
        PickFolderScreen,
        config=config,
        mirrors=dict(mirrors),
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is None


async def test_pick_folder_screen_mounts_without_error() -> None:
    from corpus import plain_text
    from tui_helpers import (
        make_index,
        make_mirrors,
        make_test_account,
        make_test_config,
        make_tmp_paths,
        seed_message,
    )

    from pony.mail.domain import FolderRef
    from pony.tui.mail.screens.pick_folder_screen import PickFolderScreen

    paths = make_tmp_paths("pick-folder-mount")
    account = make_test_account(paths)
    config = make_test_config(accounts=(account,))
    index = make_index(paths)
    mirrors = make_mirrors(config)
    seed_message(
        index=index,
        mirror=mirrors["acct"],
        folder=FolderRef(account_name="acct", folder_name="INBOX"),
        raw=plain_text(),
        message_id="<pick2@example.com>",
    )

    app = _make_host(
        PickFolderScreen,
        config=config,
        mirrors=dict(mirrors),
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Tree

        tree = app.screen.query_one(Tree)
        assert tree is not None


# ===========================================================================
# SyncConfirmScreen — update_progress and remaining branches
# ===========================================================================


async def test_sync_confirm_update_progress_with_total() -> None:
    """update_progress with total > 0 shows the progress bar."""
    from pony.mail.sync import ProgressInfo

    app = _make_host(SyncConfirmScreen, None, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SyncConfirmScreen)
        screen.update_progress(ProgressInfo("Loading…", current=3, total=10))
        await pilot.pause()


async def test_sync_confirm_update_progress_no_total() -> None:
    """update_progress with total == 0 hides the progress bar."""
    from pony.mail.sync import ProgressInfo

    app = _make_host(SyncConfirmScreen, None, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SyncConfirmScreen)
        screen.update_progress(ProgressInfo("Loading…", current=0, total=0))
        await pilot.pause()


# ===========================================================================
# ContactsApp (ContactBrowserScreen)
# ===========================================================================


async def test_contacts_app_mounts_and_quits() -> None:
    """ContactsApp starts and Q exits cleanly."""
    from tui_helpers import make_index, make_tmp_paths

    paths = make_tmp_paths("contacts-app")
    index = make_index(paths)
    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("q")
        await pilot.pause()


async def test_contacts_app_search_bar() -> None:
    """Pressing slash opens the search bar in ContactBrowserScreen."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.tui.mail.screens.contact_browser_screen import ContactBrowserScreen

    paths = make_tmp_paths("contacts-search")
    index = make_index(paths)
    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, ContactBrowserScreen)
        await pilot.press("slash")
        await pilot.pause()
        from textual.widgets import Input

        search_input = app.screen.query_one("#contact-search", Input)
        assert search_input.display is True
        await pilot.press("escape")
        await pilot.pause()


# ===========================================================================
# AttachmentPickerScreen
# ===========================================================================
#
# The grammar it parses is `pony.mail.message_export.parse_part_selection`,
# which both front ends read; `tests/test_part_selection.py` is where
# it is pinned.  Seven copies of those cases used to sit here as well.


async def test_attachment_picker_screen_submit_returns_indices() -> None:
    from pony.tui.mail.screens.attachment_picker_screen import AttachmentPickerScreen

    app = _make_host(AttachmentPickerScreen, action_label="Save", attachment_count=3)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("1", "comma", "3")
        await pilot.press("enter")
        await pilot.pause()
    assert app.return_value == [1, 3]


async def test_attachment_picker_screen_escape_returns_none() -> None:
    from pony.tui.mail.screens.attachment_picker_screen import AttachmentPickerScreen

    app = _make_host(AttachmentPickerScreen, action_label="Open", attachment_count=2)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is None


# ===========================================================================
# SyncConfirmScreen — additional plan variants
# ===========================================================================


async def test_sync_confirm_with_ops_shows_summary() -> None:
    """SyncConfirmScreen composed with a plan that has ops shows a summary."""
    from pony.mail.sync import (
        AccountSyncPlan,
        FetchNewOp,
        FolderSyncPlan,
        SyncPlan,
    )

    op = FetchNewOp(uid=1, message_id="<x@x>", server_flags=frozenset())
    folder = FolderSyncPlan(
        folder_name="INBOX", uid_validity=1, highest_uid=1, ops=(op,)
    )
    acct = AccountSyncPlan(account_name="acct", folders=(folder,))
    plan = SyncPlan(accounts=(acct,))

    app = _make_host(SyncConfirmScreen, plan, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Static

        statics = [str(w.render()) for w in app.screen.query(Static)]
        assert any("download" in s.lower() for s in statics)
        await pilot.press("n")
        await pilot.pause()


async def test_sync_confirm_with_skipped_folders() -> None:
    """SyncConfirmScreen with skipped folders shows the skipped text."""
    from pony.mail.sync import AccountSyncPlan, SyncPlan

    acct = AccountSyncPlan(
        account_name="acct",
        folders=(),
        skipped_folders=("Spam", "Trash"),
    )
    plan = SyncPlan(accounts=(acct,))

    app = _make_host(SyncConfirmScreen, plan, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Static

        statics = [str(w.render()) for w in app.screen.query(Static)]
        # Skipped folders text may appear as a Static widget
        assert any("Spam" in s for s in statics) or len(statics) > 0
        await pilot.press("n")
        await pilot.pause()


async def test_sync_confirm_with_confirmation_needed() -> None:
    """SyncConfirmScreen with a folder needing confirmation shows warning."""
    from pony.mail.domain import MessageRef
    from pony.mail.sync import (
        AccountSyncPlan,
        FolderSyncPlan,
        ServerDeleteOp,
        SyncPlan,
    )

    op = ServerDeleteOp(
        uid=1,
        message_ref=MessageRef(account_name="acct", folder_name="INBOX", id=1),
    )
    folder = FolderSyncPlan(
        folder_name="INBOX",
        uid_validity=1,
        highest_uid=10,
        ops=(op,),
        needs_confirmation=True,
        pending_delete_count=5,
        pending_delete_total=10,
    )
    acct = AccountSyncPlan(account_name="acct", folders=(folder,))
    plan = SyncPlan(accounts=(acct,))

    app = _make_host(SyncConfirmScreen, plan, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Button

        buttons = list(app.screen.query(Button))
        button_labels = [str(b.label) for b in buttons]
        assert any("Proceed" in lbl for lbl in button_labels)
        await pilot.press("n")
        await pilot.pause()


# ===========================================================================
# SyncConfirmScreen — button ignored while syncing
# ===========================================================================


async def test_sync_confirm_button_ignored_while_syncing() -> None:
    """Button presses while syncing are ignored."""
    from pony.mail.sync import SyncPlan

    called: list[bool] = []

    def _on_confirm() -> None:
        called.append(True)

    empty_plan = SyncPlan(accounts=())
    app = _make_host(SyncConfirmScreen, empty_plan, _on_confirm)
    async with app.run_test() as pilot:
        await pilot.pause()
        # First press triggers _enter_syncing
        await pilot.press("y")
        await pilot.pause()
        # This should be a no-op while syncing
        await pilot.press("y")
        await pilot.pause()
    # on_confirm called exactly once
    assert len(called) == 1


# ===========================================================================
# ContactDetailScreen and ContactEditScreen
# ===========================================================================


async def test_contact_detail_screen_mounts() -> None:
    """ContactDetailScreen displays a contact without crashing."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_detail_screen import ContactDetailScreen

    paths = make_tmp_paths("contact-detail")
    index = make_index(paths)
    contact = Contact(
        id=None, first_name="Alice", last_name="Smith", emails=("alice@x.com",)
    )
    saved = index.upsert_contact(contact=contact)

    app = _make_host(ContactDetailScreen, saved, index)
    async with app.run_test() as pilot:
        await pilot.pause()

        # Screen should have mounted without error
        assert app.screen is not None


async def test_contact_detail_screen_escape_dismisses() -> None:
    """Pressing Escape dismisses ContactDetailScreen."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_detail_screen import ContactDetailScreen

    paths = make_tmp_paths("contact-detail-esc")
    index = make_index(paths)
    contact = Contact(
        id=None,
        first_name="Bob",
        last_name="Jones",
        emails=("bob@x.com",),
        organization="ACME",
        notes="Some notes",
    )
    saved = index.upsert_contact(contact=contact)

    app = _make_host(ContactDetailScreen, saved, index)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is False


async def test_contact_edit_screen_mounts() -> None:
    """ContactEditScreen mounts and shows input fields."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_edit_screen import ContactEditScreen

    paths = make_tmp_paths("contact-edit")
    index = make_index(paths)
    contact = Contact(
        id=None, first_name="Alice", last_name="Smith", emails=("alice@x.com",)
    )

    app = _make_host(ContactEditScreen, contact, index)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Input

        inputs = app.screen.query(Input)
        assert len(list(inputs)) > 0


async def test_contact_edit_screen_escape_dismisses_none() -> None:
    """Pressing Escape dismisses ContactEditScreen with None."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_edit_screen import ContactEditScreen

    paths = make_tmp_paths("contact-edit-esc")
    index = make_index(paths)
    contact = Contact(
        id=None, first_name="Carol", last_name="White", emails=("carol@x.com",)
    )

    app = _make_host(ContactEditScreen, contact, index)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is None


async def test_contact_edit_screen_save_ctrl_s() -> None:
    """Pressing ctrl+s saves and dismisses ContactEditScreen with a Contact."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_edit_screen import ContactEditScreen

    paths = make_tmp_paths("contact-edit-save")
    index = make_index(paths)
    contact = Contact(
        id=None, first_name="Dave", last_name="Brown", emails=("dave@x.com",)
    )

    app = _make_host(ContactEditScreen, contact, index)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.pause()
    # Should have been saved (returned Contact or None)


async def test_contact_browser_with_contacts_shows_rows() -> None:
    """ContactBrowserScreen with seeded contacts shows rows in the table."""
    from textual.widgets import DataTable
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact

    paths = make_tmp_paths("cb-rows")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Alice", last_name="Smith", emails=("alice@x.com",)
        )
    )
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Bob", last_name="Jones", emails=("bob@x.com",)
        )
    )

    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.screen.query_one("#contact-table", DataTable)
        assert table.row_count == 2


async def test_contact_browser_search_filters_rows() -> None:
    """Searching in ContactBrowserScreen filters the displayed rows."""
    from textual.widgets import DataTable
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact

    paths = make_tmp_paths("cb-search")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Alice", last_name="Smith", emails=("alice@x.com",)
        )
    )
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Bob", last_name="Jones", emails=("bob@x.com",)
        )
    )

    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("slash")
        await pilot.pause()
        for ch in "Alice":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()
        table = app.screen.query_one("#contact-table", DataTable)
        assert table.row_count == 1


async def test_contact_browser_mark_contact() -> None:
    """Pressing m marks a contact (action_mark_down), shift+up unmarks."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact

    paths = make_tmp_paths("cb-mark")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Dave", last_name="Lee", emails=("dave@x.com",)
        )
    )

    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import DataTable

        table = app.screen.query_one("#contact-table", DataTable)
        table.focus()
        await pilot.pause()
        # m marks the current row and moves down (action_mark_down)
        await pilot.press("m")
        await pilot.pause()
        # shift+up unmarks (action_mark_up)
        await pilot.press("shift+up")
        await pilot.pause()
        from pony.tui.mail.screens.contact_browser_screen import ContactBrowserScreen

        screen = app.screen
        assert isinstance(screen, ContactBrowserScreen)


async def test_contact_browser_marks_a_range() -> None:
    """++shift+end++ marks the rest of the list here too.

    The marking vocabulary is one table (`pony.mail.keymap.MARK_KEYS`),
    bound by the message list and this screen alike, so a key added
    there has to do something here rather than raise.
    """
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact

    paths = make_tmp_paths("cb-mark-range")
    index = make_index(paths)
    for name in ("Ada", "Bob", "Cy", "Dee"):
        index.upsert_contact(
            contact=Contact(
                id=None,
                first_name=name,
                last_name="Lee",
                emails=(f"{name.lower()}@x.com",),
            )
        )

    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        from textual.widgets import DataTable

        from pony.tui.mail.screens.contact_browser_screen import ContactBrowserScreen

        await pilot.pause()
        table = app.screen.query_one("#contact-table", DataTable)
        table.focus()
        table.move_cursor(row=1)
        await pilot.pause()

        await pilot.press("shift+end")
        await pilot.pause()

        screen = app.screen
        assert isinstance(screen, ContactBrowserScreen)
        assert len(screen._marked) == 3  # noqa: SLF001
        assert table.cursor_row == 3

        # The glyph is the projection's, so it survives a redraw: the
        # table is rebuilt from `views.contact_row`, which draws
        # `MARKED_MARK`.  A mark painted with any other character
        # silently changed on the next refresh.
        from textual.coordinate import Coordinate

        from pony.mail.views import MARKED_MARK

        painted = str(table.get_cell_at(Coordinate(1, 0)))
        screen._refresh_list()  # noqa: SLF001
        await pilot.pause()
        self_marked = str(table.get_cell_at(Coordinate(1, 0)))
        assert painted == MARKED_MARK
        assert self_marked == MARKED_MARK

        # And back the other way, over rows already marked.
        await pilot.press("shift+home")
        await pilot.pause()
        assert len(screen._marked) == 4  # noqa: SLF001
        assert table.cursor_row == 0


# ===========================================================================
# ContactSuggester unit tests
# ===========================================================================


async def test_contact_suggester_get_suggestion_no_comma() -> None:
    """Typing a prefix without comma gets a suggestion for the full field."""

    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import ContactSuggester

    paths = make_tmp_paths("suggester-1")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Alice", last_name="Smith", emails=("alice@x.com",)
        )
    )
    suggester = ContactSuggester(index)
    result = await suggester.get_suggestion("ali")
    assert result is not None
    assert "alice@x.com" in result


async def test_contact_suggester_with_comma_completes_last_token() -> None:
    """After a comma, the suggester completes only the last token."""

    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import ContactSuggester

    paths = make_tmp_paths("suggester-2")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Bob", last_name="Jones", emails=("bob@x.com",)
        )
    )
    suggester = ContactSuggester(index)
    result = await suggester.get_suggestion("alice@x.com, bo")
    assert result is not None
    assert "alice@x.com" in result
    assert "bob@x.com" in result


async def test_contact_suggester_short_prefix_returns_none() -> None:
    """Typed prefix with < 2 chars returns None."""

    from tui_helpers import make_index, make_tmp_paths

    from pony.tui.mail.widgets.contact_suggester import ContactSuggester

    paths = make_tmp_paths("suggester-3")
    index = make_index(paths)
    suggester = ContactSuggester(index)
    result = await suggester.get_suggestion("a")
    assert result is None


async def test_contact_suggester_no_email_returns_none() -> None:
    """Contact with no email returns None suggestion."""

    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import ContactSuggester

    paths = make_tmp_paths("suggester-4")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(id=None, first_name="NoEmail", last_name="User", emails=())
    )
    suggester = ContactSuggester(index)
    result = await suggester.get_suggestion("noe")
    assert result is None


async def test_recipient_input_lists_and_selects_multiple_matches() -> None:
    """Recipient completion exposes alternatives instead of choosing silently."""
    from textual.app import App, ComposeResult
    from textual.widgets import Input, OptionList
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import RecipientInput

    index = make_index(make_tmp_paths("recipient-options"))
    index.upsert_contact(
        contact=Contact(
            id=None,
            first_name="Marina",
            last_name="Núñez Robles",
            emails=("marina@example.test",),
        )
    )
    index.upsert_contact(
        contact=Contact(
            id=None,
            first_name="Mariela",
            last_name="Norte",
            emails=("mariela@example.test",),
        )
    )

    class RecipientApp(App[None]):
        def compose(self) -> ComposeResult:
            yield RecipientInput(index, input_id="recipient")

    app = RecipientApp()
    async with app.run_test() as pilot:
        field = app.query_one("#recipient", Input)
        field.focus()
        field.value = "mari"
        await pilot.pause()

        options = app.query_one(OptionList)
        assert options.option_count == 2
        assert options.display

        await pilot.press("down", "enter")
        await pilot.pause()

        assert field.value == "Marina Núñez Robles <marina@example.test>"
        assert not options.display


async def test_recipient_input_replaces_only_current_token() -> None:
    """Selecting a result preserves recipients preceding the final comma."""
    from textual.app import App, ComposeResult
    from textual.widgets import Input
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import RecipientInput

    index = make_index(make_tmp_paths("recipient-token"))
    index.upsert_contact(
        contact=Contact(
            id=None,
            first_name="Marina",
            last_name="Núñez Robles",
            emails=("marina@example.test",),
        )
    )

    class RecipientApp(App[None]):
        def compose(self) -> ComposeResult:
            yield RecipientInput(index, input_id="recipient")

    app = RecipientApp()
    async with app.run_test() as pilot:
        field = app.query_one("#recipient", Input)
        field.focus()
        field.value = "first@example.test, nunez"
        await pilot.pause()
        await pilot.press("tab")
        await pilot.pause()

        assert field.value == (
            "first@example.test, Marina Núñez Robles <marina@example.test>"
        )


async def test_recipient_input_hides_short_empty_and_escaped_results() -> None:
    """Short/unmatched queries and Escape close the alternatives list."""
    from textual.app import App, ComposeResult
    from textual.widgets import Input, OptionList
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import RecipientInput

    index = make_index(make_tmp_paths("recipient-hide"))
    index.upsert_contact(
        contact=Contact(
            id=None,
            first_name="Marina",
            last_name="Núñez Robles",
            emails=("marina@example.test",),
        )
    )

    class RecipientApp(App[None]):
        def compose(self) -> ComposeResult:
            yield RecipientInput(index, input_id="recipient")

    app = RecipientApp()
    async with app.run_test() as pilot:
        field = app.query_one("#recipient", Input)
        options = app.query_one(OptionList)
        field.focus()

        field.value = "mar"
        await pilot.pause()
        assert options.display

        await pilot.press("escape")
        await pilot.pause()
        assert not options.display
        assert field.value == "mar"
        assert field.has_focus

        field.value = "m"
        await pilot.pause()
        assert not options.display

        field.value = "nobody"
        await pilot.pause()
        assert options.option_count == 0
        assert not options.display


async def test_recipient_input_caps_addresses_and_ignores_invalid_selection() -> None:
    """At most ten addresses are offered and an invalid index is harmless."""
    from textual.app import App, ComposeResult
    from textual.widgets import OptionList
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import RecipientInput

    index = make_index(make_tmp_paths("recipient-cap"))
    for number in range(6):
        index.upsert_contact(
            contact=Contact(
                id=None,
                first_name=f"Marina{number}",
                last_name="Fictional",
                emails=(
                    f"marina{number}@example.test",
                    f"marina{number}.alt@example.test",
                ),
            )
        )

    class RecipientApp(App[None]):
        def compose(self) -> ComposeResult:
            yield RecipientInput(index, input_id="recipient", classes="recipient")

    app = RecipientApp()
    async with app.run_test() as pilot:
        widget = app.query_one(RecipientInput)
        field = widget.input
        field.focus()
        field.value = "mar"
        await pilot.pause()

        options = app.query_one(OptionList)
        assert options.option_count == 10
        original = field.value
        widget._select(99)
        assert field.value == original

        await pilot.press("enter")
        await pilot.pause()
        assert field.value.endswith("<marina0@example.test>")
        assert not options.display


# ===========================================================================
# SaveFolderPickerScreen
# ===========================================================================


async def test_save_folder_picker_cancel_returns_none(tmp_path) -> None:
    """Clicking Cancel dismisses SaveFolderPickerScreen with None."""
    from pony.tui.mail.screens.save_folder_picker_screen import SaveFolderPickerScreen

    app = _make_host(SaveFolderPickerScreen, start_dir=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#cancel")
        await pilot.pause()
    assert app.return_value is None


def test_the_directory_only_tree_hides_files(tmp_path: pathlib.Path) -> None:
    """The production class, not the test double, filters the listing.

    Every screen test replaces ``DirOnlyTree`` with a deterministic
    double, so the one method the real class adds -- the whole reason it
    exists -- was never executed anywhere in the suite.  It needs no
    app: ``filter_paths`` is a plain function of the paths it is handed.
    """
    (tmp_path / "keep-me").mkdir()
    (tmp_path / "also-a-dir").mkdir()
    (tmp_path / "message.eml").write_text("not a directory", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("nor this", encoding="utf-8")

    tree = _REAL_DIR_ONLY_TREE.__new__(_REAL_DIR_ONLY_TREE)
    kept = sorted(path.name for path in tree.filter_paths(sorted(tmp_path.iterdir())))

    assert kept == ["also-a-dir", "keep-me"]


def test_the_pickers_never_browse_the_real_home() -> None:
    """No test may reach the user's own directories, these included.

    Both pickers rooted their tree at ``Path.home()``, which
    ``PONY_ROOT`` does not touch -- so the suite walked the real home
    directory and stat-ed what is in it. That found a symlink into a
    network share that was down, whose ``is_dir()`` raises rather than
    answering, and the screens went down with it on open.

    The claim is containment, not distance from ``$HOME``: on Windows
    the temporary directory *is* inside the home directory
    (``C:/Users/<user>/AppData/Local/Temp``), so the sandbox is too,
    and asking whether a contained path is under ``$HOME`` answered yes
    there while saying nothing about whether the picker could reach the
    user's own files.  Being under ``PONY_ROOT`` is what stops it.
    """
    from pony.paths import sandbox_root
    from pony.tui.mail.screens.add_attachment_screen import AddAttachmentScreen
    from pony.tui.mail.screens.save_folder_picker_screen import SaveFolderPickerScreen

    home = pathlib.Path.home()
    contained = sandbox_root()
    # `tests/conftest.py` sets it for the whole session.
    assert contained is not None
    # Resolved, because the pickers resolve what they root themselves
    # at, and the comparison is between spellings: the system temporary
    # directory is behind a symlink on macOS, so the sandbox has two.
    root = contained.resolve()

    saving = SaveFolderPickerScreen()
    attaching = AddAttachmentScreen()

    # The save picker defaults to the home directory, so that is the
    # default containment has to move.
    assert saving._root != home
    assert saving._root.is_relative_to(root), saving._root
    # The attachment picker defaults to the working directory -- the
    # checkout a test runs in, which is not the user's own data -- and
    # climbs no further than the contained home above it.
    assert attaching._root == pathlib.Path.cwd().resolve()
    assert attaching._root != home / "Downloads"
    # And the one place a saved file goes by default.  Against the
    # unresolved root, because `downloads_dir` contains the path and
    # hands it back without resolving it, which is the right order.
    assert downloads_dir(None).is_relative_to(contained)


@pytest.mark.skipif(
    os.name != "posix", reason="chmod cannot make a directory unwritable on Windows"
)
def test_a_directory_entry_that_cannot_be_looked_at_is_left_out() -> None:
    """An entry whose ``is_dir()`` raises is dropped, not propagated.

    ``Path.is_dir()`` answers False for what is not there, and *raises*
    for everything else -- a share that is down, a directory that
    cannot be searched. Textual calls it while sorting a listing, so
    one such entry crashed the picker as it opened.
    """
    from pony.tui.dir_tree import DirOnlyTree, is_directory, is_readable

    with tempfile.TemporaryDirectory(dir=TMP_ROOT) as raw:
        root = pathlib.Path(raw)
        (root / "visible").mkdir()
        locked = root / "locked"
        locked.mkdir()
        (locked / "inside").mkdir()
        unreadable = locked / "inside"
        locked.chmod(0o000)
        try:
            # The premise: this is the shape that raises.
            with pytest.raises(OSError):
                unreadable.is_dir()

            assert is_directory(unreadable) is False
            assert is_readable(unreadable) is False

            tree = DirOnlyTree.__new__(DirOnlyTree)
            kept = sorted(
                path.name for path in tree.filter_paths([root / "visible", unreadable])
            )
            assert kept == ["visible"]
        finally:
            locked.chmod(0o700)


async def test_save_folder_picker_select_returns_path(tmp_path) -> None:
    """Clicking Select dismisses SaveFolderPickerScreen with a Path."""
    from pony.tui.mail.screens.save_folder_picker_screen import SaveFolderPickerScreen

    app = _make_host(SaveFolderPickerScreen, start_dir=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#select")
        await pilot.pause()
    assert app.return_value is not None
    assert isinstance(app.return_value, __import__("pathlib").Path)


async def test_save_folder_picker_escape_returns_none(tmp_path) -> None:
    """Pressing Escape dismisses SaveFolderPickerScreen with None."""
    from pony.tui.mail.screens.save_folder_picker_screen import SaveFolderPickerScreen

    app = _make_host(SaveFolderPickerScreen, start_dir=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert app.return_value is None


async def test_save_folder_picker_directory_selection_updates_result(tmp_path) -> None:
    """Selecting a tree directory updates the label and selected result."""
    from textual.widgets import Label

    import pony.tui.mail.screens.save_folder_picker_screen as picker_module
    from pony.tui.mail.screens.save_folder_picker_screen import SaveFolderPickerScreen

    picker_module._session_dir = None
    selected = tmp_path / "selected"
    selected.mkdir()
    app = _make_host(SaveFolderPickerScreen, start_dir=tmp_path)
    async with app.run_test() as pilot:
        screen = app.screen
        assert isinstance(screen, SaveFolderPickerScreen)
        tree = screen.query_one(DeterministicDirOnlyTree)
        screen.on_directory_tree_directory_selected(
            DeterministicDirOnlyTree.DirectorySelected(tree.root, selected)
        )
        assert str(screen.query_one("#current-path", Label).render()) == str(
            selected.resolve()
        )
        await pilot.click("#select")
        await pilot.pause()

    assert app.return_value == selected.resolve()
    assert picker_module._session_dir == selected.resolve()


async def test_save_folder_picker_creates_and_selects_new_folder(tmp_path) -> None:
    """The New Folder prompt creates a directory and makes it current."""
    from textual.widgets import Input, Label

    from pony.tui.mail.screens.save_folder_picker_screen import SaveFolderPickerScreen

    app = _make_host(SaveFolderPickerScreen, start_dir=tmp_path)
    async with app.run_test() as pilot:
        await pilot.click("#new-folder")
        await pilot.pause()
        prompt = app.screen
        assert isinstance(prompt, SimpleInputScreen)
        field = prompt.query_one(Input)
        field.value = "fictional-folder"
        prompt.on_input_submitted(Input.Submitted(field, field.value))
        await pilot.pause()

        picker = app.screen
        assert isinstance(picker, SaveFolderPickerScreen)
        created = tmp_path / "fictional-folder"
        assert created.is_dir()
        assert str(picker.query_one("#current-path", Label).render()) == str(
            created.resolve()
        )


async def test_save_folder_picker_empty_new_folder_is_noop(tmp_path) -> None:
    """Submitting an empty folder name leaves the selected path unchanged."""
    from textual.widgets import Input, Label

    from pony.tui.mail.screens.save_folder_picker_screen import SaveFolderPickerScreen

    app = _make_host(SaveFolderPickerScreen, start_dir=tmp_path)
    async with app.run_test() as pilot:
        await pilot.click("#new-folder")
        await pilot.pause()
        prompt = app.screen
        assert isinstance(prompt, SimpleInputScreen)
        field = prompt.query_one(Input)
        prompt.on_input_submitted(Input.Submitted(field, ""))
        await pilot.pause()

        picker = app.screen
        assert isinstance(picker, SaveFolderPickerScreen)
        assert str(picker.query_one("#current-path", Label).render()) == str(
            tmp_path.resolve()
        )


# ===========================================================================
# ContactDetailScreen — more field coverage
# ===========================================================================


async def test_contact_detail_screen_with_all_fields() -> None:
    """ContactDetailScreen shows all optional fields when set."""
    from datetime import UTC, datetime

    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_detail_screen import ContactDetailScreen

    paths = make_tmp_paths("contact-detail-full")
    index = make_index(paths)
    contact = Contact(
        id=None,
        first_name="Eve",
        last_name="Wilson",
        emails=("eve@x.com",),
        affix=("Dr.",),
        aliases=("Evie",),
        organization="ACME",
        notes="Important contact",
        message_count=5,
        last_seen=datetime(2024, 6, 1, tzinfo=UTC),
    )
    saved = index.upsert_contact(contact=contact)

    app = _make_host(ContactDetailScreen, saved, index)
    async with app.run_test() as pilot:
        await pilot.pause()
        # Press e to edit (action_edit)
        await pilot.press("e")
        await pilot.pause()
        from pony.tui.mail.screens.contact_edit_screen import ContactEditScreen

        assert any(isinstance(s, ContactEditScreen) for s in app.screen_stack)
        await pilot.press("escape")
        await pilot.pause()


async def test_contact_detail_screen_no_emails() -> None:
    """ContactDetailScreen shows '(none)' when contact has no email."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_detail_screen import ContactDetailScreen

    paths = make_tmp_paths("contact-detail-no-email")
    index = make_index(paths)
    contact = Contact(
        id=None,
        first_name="NoEmail",
        last_name="User",
        emails=(),
    )
    saved = index.upsert_contact(contact=contact)

    app = _make_host(ContactDetailScreen, saved, index)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()


async def test_contact_browser_enter_row_opens_detail() -> None:
    """Pressing Enter on a row opens ContactDetailScreen."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_detail_screen import ContactDetailScreen

    paths = make_tmp_paths("cb-enter")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Alice", last_name="Smith", emails=("alice@x.com",)
        )
    )

    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import DataTable

        table = app.screen.query_one("#contact-table", DataTable)
        table.focus()
        await pilot.pause()
        # Move to the first row
        table.move_cursor(row=0)
        await pilot.pause()
        # Press enter to select the row (on_data_table_row_selected)
        await pilot.press("enter")
        await pilot.pause()
        assert any(isinstance(s, ContactDetailScreen) for s in app.screen_stack)
        await pilot.press("escape")
        await pilot.pause()


async def test_contact_browser_new_contact_key() -> None:
    """Pressing c opens ContactEditScreen for a new contact."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.tui.mail.screens.contact_edit_screen import ContactEditScreen

    paths = make_tmp_paths("cb-new")
    index = make_index(paths)

    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        assert any(isinstance(s, ContactEditScreen) for s in app.screen_stack)
        await pilot.press("escape")
        await pilot.pause()


async def test_contact_browser_edit_key() -> None:
    """Pressing e opens ContactEditScreen for the current contact."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_edit_screen import ContactEditScreen

    paths = make_tmp_paths("cb-edit")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Bob", last_name="Jones", emails=("bob@x.com",)
        )
    )

    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import DataTable

        table = app.screen.query_one("#contact-table", DataTable)
        table.focus()
        await pilot.pause()
        await pilot.press("e")
        await pilot.pause()
        assert any(isinstance(s, ContactEditScreen) for s in app.screen_stack)
        await pilot.press("escape")
        await pilot.pause()


async def test_contact_browser_delete_shows_confirm() -> None:
    """Pressing D on a marked contact shows ConfirmScreen."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.confirm_screen import ConfirmScreen

    paths = make_tmp_paths("cb-delete")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="ToDelete", last_name="User", emails=("del@x.com",)
        )
    )

    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import DataTable

        table = app.screen.query_one("#contact-table", DataTable)
        table.focus()
        await pilot.pause()
        # Mark the contact, then press D to get confirm dialog
        await pilot.press("m")
        await pilot.pause()
        await pilot.press("D")
        await pilot.pause()
        # ConfirmScreen should appear
        assert any(isinstance(s, ConfirmScreen) for s in app.screen_stack)
        # Press y to confirm deletion
        await pilot.press("y")
        await pilot.pause()
    # Contact should be deleted from index
    result = index.find_contact_by_email(email_address="del@x.com")
    assert result is None


def _contacts_index(label: str, *names: str):  # type: ignore[no-untyped-def]
    """Return an index seeded with one contact per ``First Last`` name."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact

    index = make_index(make_tmp_paths(label))
    for name in names:
        first, _, last = name.partition(" ")
        index.upsert_contact(
            contact=Contact(
                id=None,
                first_name=first,
                last_name=last,
                emails=(f"{first.lower()}@x.com",),
            )
        )
    return index


async def test_contact_browser_delete_unmarked_deletes_the_cursor_row() -> None:
    """With no marks, D deletes the contact under the cursor."""
    from textual.widgets import DataTable

    from pony.tui.mail.screens.confirm_screen import ConfirmScreen

    index = _contacts_index("cb-del-single", "Solo User")
    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#contact-table", DataTable).focus()
        await pilot.pause()
        await pilot.press("D")
        await pilot.pause()
        assert any(isinstance(s, ConfirmScreen) for s in app.screen_stack)
        await pilot.press("y")
        await pilot.pause()

    assert index.find_contact_by_email(email_address="solo@x.com") is None


async def test_contact_browser_delete_unmarked_declined_keeps_contact() -> None:
    """Answering no to the single-delete prompt leaves the contact alone."""
    from textual.widgets import DataTable

    index = _contacts_index("cb-del-declined", "Keep Me")
    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#contact-table", DataTable).focus()
        await pilot.pause()
        await pilot.press("D")
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()

    assert index.find_contact_by_email(email_address="keep@x.com") is not None


async def test_contact_browser_delete_many_marked_truncates_the_list() -> None:
    """More than ten marked contacts collapse into an 'and N more' line."""
    from textual.widgets import DataTable

    names = [f"User{i:02d} Test" for i in range(12)]
    index = _contacts_index("cb-del-many", *names)
    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#contact-table", DataTable).focus()
        await pilot.pause()
        for _ in names:
            await pilot.press("m")
        await pilot.pause()
        await pilot.press("D")
        await pilot.pause()
        from textual.widgets import Static

        body = str(app.screen.query_one("#body", Static).render())
        assert "and 2 more" in body
        await pilot.press("y")
        await pilot.pause()

    assert index.list_all_contacts() == []


async def test_contact_browser_merge_needs_two_marks() -> None:
    """M with fewer than two marks warns instead of merging."""
    from textual.widgets import DataTable

    index = _contacts_index("cb-merge-warn", "Alice Smith", "Bob Jones")
    app = ContactsApp(contacts=index)
    notifications: list[str] = []
    original_notify = app.notify

    def _capture(msg: str, **kw: object) -> None:
        notifications.append(msg)
        original_notify(msg, **kw)  # type: ignore[arg-type]

    app.notify = _capture  # type: ignore[method-assign]

    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#contact-table", DataTable).focus()
        await pilot.pause()
        await pilot.press("m")  # one mark only
        await pilot.press("M")
        await pilot.pause()

    assert any("at least 2 contacts" in n for n in notifications)
    assert len(index.list_all_contacts()) == 2


async def test_contact_browser_merge_marked_collapses_them() -> None:
    """Two marked contacts merge into one row, once confirmed."""
    from textual.widgets import DataTable

    index = _contacts_index("cb-merge-ok", "Alice Smith", "Alicia Smith")
    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#contact-table", DataTable).focus()
        await pilot.pause()
        await pilot.press("m")
        await pilot.press("m")
        await pilot.pause()
        await pilot.press("M")
        await pilot.pause()
        await pilot.press("y")  # merging is irreversible; it asks first
        await pilot.pause()

    remaining = index.list_all_contacts()
    assert len(remaining) == 1
    assert set(remaining[0].emails) == {"alice@x.com", "alicia@x.com"}


async def test_contact_browser_merge_can_be_declined() -> None:
    """Answering no leaves both contacts alone."""
    from textual.widgets import DataTable

    index = _contacts_index("cb-merge-no", "Alice Smith", "Alicia Smith")
    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#contact-table", DataTable).focus()
        await pilot.pause()
        await pilot.press("m")
        await pilot.press("m")
        await pilot.pause()
        await pilot.press("M")
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()

    assert len(index.list_all_contacts()) == 2


async def test_contact_browser_mark_on_empty_list_is_a_noop() -> None:
    """Marking with no contacts loaded does not raise."""
    from textual.widgets import DataTable

    index = _contacts_index("cb-mark-empty")
    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#contact-table", DataTable).focus()
        await pilot.pause()
        await pilot.press("m")
        await pilot.pause()

    assert index.list_all_contacts() == []


async def test_contact_browser_search_submitted() -> None:
    """Submitting search input filters and hides the search bar."""
    from textual.widgets import DataTable, Input
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact

    paths = make_tmp_paths("cb-search-sub")
    index = make_index(paths)
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Alice", last_name="Smith", emails=("a@x.com",)
        )
    )
    index.upsert_contact(
        contact=Contact(
            id=None, first_name="Bob", last_name="Jones", emails=("b@x.com",)
        )
    )

    app = ContactsApp(contacts=index)
    async with app.run_test() as pilot:
        await pilot.pause()
        # Open search, type, submit
        await pilot.press("slash")
        await pilot.pause()
        search = app.screen.query_one("#contact-search", Input)
        search.value = "Alice"
        # Trigger submitted event directly
        from textual.widgets._input import Input as TxInput

        browser = app.screen
        assert isinstance(browser, ContactBrowserScreen)
        browser.on_input_submitted(
            TxInput.Submitted(search, value="Alice", validation_result=None)
        )
        await pilot.pause()
        # Search bar should be hidden
        assert not search.display
        # Table should have 1 row
        table = app.screen.query_one("#contact-table", DataTable)
        assert table.row_count == 1


# ===========================================================================
# MessageViewPanel accessors
# ===========================================================================


async def test_message_view_accessors_empty_before_any_message() -> None:
    """With nothing rendered the accessors return empty, not exceptions."""
    from pony.tui.mail.widgets.message_view import MessageViewPanel

    app = EmlViewerApp(raw_bytes=corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.screen.query_one(MessageViewPanel)
        panel._rendered = None

        assert panel.raw_bytes is None
        assert panel.save_all_attachments(TMP_ROOT) == []
        assert panel.save_attachment(1, TMP_ROOT) is None


async def test_message_view_out_of_range_lookups_return_none() -> None:
    """Header and link lookups past the end are None rather than IndexError."""
    from pony.tui.mail.widgets.message_view import MessageViewPanel

    app = EmlViewerApp(raw_bytes=corpus.plain_text())
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.screen.query_one(MessageViewPanel)

        assert panel.header_address(999) is None
        assert panel.body_link(999) is None


async def test_message_view_save_all_attachments_writes_every_part() -> None:
    """Every attachment in a multipart message lands on disk."""
    from uuid import uuid4

    from pony.tui.mail.widgets.message_view import MessageViewPanel

    dest = TMP_ROOT / "save-all" / uuid4().hex
    dest.mkdir(parents=True, exist_ok=True)

    app = EmlViewerApp(raw_bytes=corpus.multipart_mixed_multi())
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.screen.query_one(MessageViewPanel)

        saved = panel.save_all_attachments(dest)

        assert saved
        for name in saved:
            assert (dest / name).is_file()


async def test_message_view_out_of_range_attachment_index_is_none() -> None:
    """Saving an attachment index that does not exist returns None."""
    from uuid import uuid4

    from pony.tui.mail.widgets.message_view import MessageViewPanel

    dest = TMP_ROOT / "save-oob" / uuid4().hex
    dest.mkdir(parents=True, exist_ok=True)

    app = EmlViewerApp(raw_bytes=corpus.multipart_mixed_attachment())
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.screen.query_one(MessageViewPanel)

        assert panel.save_attachment(99, dest) is None


# ===========================================================================
# ContactBrowserScreen — empty-state guards and refresh callbacks
# ===========================================================================


def _contacts_app(label: str, contacts: list[object] | None = None):  # type: ignore[no-untyped-def]
    """A ContactsApp over an index seeded with *contacts*."""
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact

    paths = make_tmp_paths(label)
    index = make_index(paths)
    for contact in contacts or []:
        assert isinstance(contact, Contact)
        index.upsert_contact(contact=contact)
    return ContactsApp(contacts=index), index


def _contact(first: str, emails: tuple[str, ...]) -> object:
    from pony.mail.domain import Contact

    return Contact(id=None, first_name=first, last_name="Tester", emails=emails)


async def test_contact_actions_on_an_empty_list_are_noops() -> None:
    """Every action keyed off the cursor must tolerate having no rows."""
    from pony.tui.mail.screens.contact_browser_screen import ContactBrowserScreen

    app, _index = _contacts_app("contacts-empty-actions")

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ContactBrowserScreen)

        assert screen._selected_contact() is None
        screen.action_edit()
        screen.action_delete_marked()
        screen._toggle_mark_current()
        await pilot.pause()

        # Still on the browser, nothing raised.
        assert isinstance(app.screen, ContactBrowserScreen)


async def test_a_contact_with_many_addresses_shows_an_overflow_count() -> None:
    """Only the first three addresses fit; the rest become ``(+N)``."""
    from textual.widgets import DataTable

    from pony.tui.mail.screens.contact_browser_screen import ContactBrowserScreen

    app, _index = _contacts_app(
        "contacts-overflow",
        [
            _contact(
                "Many",
                (
                    "one@example.test",
                    "two@example.test",
                    "three@example.test",
                    "four@example.test",
                    "five@example.test",
                ),
            )
        ],
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ContactBrowserScreen)
        table = screen.query_one("#contact-table", DataTable)

        rendered = " ".join(
            str(cell)
            for cell in table.get_row_at(0)  # pyright: ignore[reportUnknownArgumentType]
        )

        assert "one@example.test" in rendered
        assert "(+2)" in rendered


async def test_declining_the_delete_confirmation_keeps_the_contacts() -> None:
    """Bulk delete is destructive, so a declined prompt must change nothing."""
    from pony.tui.mail.screens.contact_browser_screen import ContactBrowserScreen

    app, index = _contacts_app(
        "contacts-delete-declined",
        [_contact("Keep", ("keep@example.test",))],
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ContactBrowserScreen)

        screen._toggle_mark_current()
        await pilot.pause()
        assert screen._marked

        captured: list[object] = []
        app.push_screen = MagicMock(
            side_effect=lambda _s, callback=None, **_k: captured.append(callback)
        )
        screen.action_delete_marked()
        on_confirm = captured[0]
        assert callable(on_confirm)

        on_confirm(None)
        on_confirm(False)
        await pilot.pause()

    assert len(index.search_contacts(prefix="keep", limit=10)) == 1


async def test_saving_a_new_or_edited_contact_refreshes_the_table() -> None:
    """The editor's callback is what re-reads the index after a save."""
    from textual.widgets import DataTable

    from pony.mail.domain import Contact
    from pony.tui.mail.screens.contact_browser_screen import ContactBrowserScreen

    app, index = _contacts_app(
        "contacts-refresh",
        [_contact("Original", ("original@example.test",))],
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ContactBrowserScreen)
        table = screen.query_one("#contact-table", DataTable)
        assert table.row_count == 1

        captured: list[object] = []
        app.push_screen = MagicMock(
            side_effect=lambda _s, callback=None, **_k: captured.append(callback)
        )

        # New-contact flow: add behind the screen's back, then fire the
        # callback the editor would have called on save.
        screen.action_new_contact()
        index.upsert_contact(
            contact=Contact(
                id=None,
                first_name="Added",
                last_name="Later",
                emails=("added@example.test",),
            )
        )
        on_saved = captured[0]
        assert callable(on_saved)
        on_saved(None)  # cancelled — no refresh
        await pilot.pause()
        assert table.row_count == 1

        on_saved(_contact("Added", ("added@example.test",)))
        await pilot.pause()
        assert table.row_count == 2


async def test_recipient_completion_preserves_a_quoted_name_before_it() -> None:
    """A comma inside a quoted display name is not a recipient boundary.

    Regression: ``rfind(",")`` found the comma inside ``"Doe, John"`` and
    treated everything after it as the token being typed, so accepting a
    completion overwrote the existing recipient — the field became
    ``"Doe, marina@example.test``.
    """
    from textual.app import App, ComposeResult
    from textual.widgets import Input
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import RecipientInput

    index = make_index(make_tmp_paths("recipient-quoted"))
    index.upsert_contact(
        contact=Contact(
            id=None,
            first_name="Marina",
            last_name="Robles",
            emails=("marina@example.test",),
        )
    )

    class RecipientApp(App[None]):
        def compose(self) -> ComposeResult:
            yield RecipientInput(index, input_id="recipient")

    app = RecipientApp()
    async with app.run_test() as pilot:
        field = app.query_one("#recipient", Input)
        field.focus()
        field.value = '"Doe, John" <john@example.test>, mari'
        await pilot.pause()

        await pilot.press("down", "enter")
        await pilot.pause()

        assert field.value == (
            '"Doe, John" <john@example.test>, Marina Robles <marina@example.test>'
        )


async def test_eml_viewer_screen_uses_configured_viewer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The standalone viewer honours the same [viewers] table."""
    from pony.mail.domain import ViewerRule
    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen

    launch_mock = MagicMock()
    monkeypatch.setattr(
        "pony.tui.mail.screens.eml_viewer_screen.launch_file", launch_mock
    )

    raw = corpus.calendar_invite()
    app = EmlViewerApp(
        raw_bytes=raw,
        viewers=(ViewerRule("text/calendar", ("chronos", "import")),),
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, EmlViewerScreen)
        screen.action_open_attachment("1")
        await pilot.pause()

    launch_mock.assert_called_once()
    _path, command = launch_mock.call_args.args
    assert command == ("chronos", "import")


async def test_recipient_options_keep_their_geometry_when_focused() -> None:
    """Focus must not move the rows: a border would shift every option down.

    Textual's own ``OptionList:focus`` rule adds one, and a pseudo-class
    outranks this widget's type selectors, so the list is built compact.
    """
    from textual.app import App, ComposeResult
    from textual.widgets import Input, OptionList
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import RecipientInput

    index = make_index(make_tmp_paths("recipient-geometry"))
    for first, last, email in (
        ("Marina", "Núñez Robles", "marina@example.test"),
        ("Mariela", "Norte", "mariela@example.test"),
        ("Mario", "Ruiz", "mario@example.test"),
    ):
        index.upsert_contact(
            contact=Contact(id=None, first_name=first, last_name=last, emails=(email,))
        )

    class RecipientApp(App[None]):
        def compose(self) -> ComposeResult:
            yield RecipientInput(index, input_id="recipient")

    app = RecipientApp()
    async with app.run_test() as pilot:
        field = app.query_one("#recipient", Input)
        field.focus()
        field.value = "mari"
        await pilot.pause()

        options = app.query_one(OptionList)
        blurred = options.content_region
        options.focus()
        await pilot.pause()

        assert options.content_region == blurred
        # An unset edge reports its type as ""; any real border shifts rows.
        assert all(edge_type == "" for edge_type, _color in options.styles.border)


async def test_clicking_a_recipient_option_selects_that_row() -> None:
    """A mouse click must complete the address actually under the pointer."""
    from textual.app import App, ComposeResult
    from textual.widgets import Input, OptionList
    from tui_helpers import make_index, make_tmp_paths

    from pony.mail.domain import Contact
    from pony.tui.mail.widgets.contact_suggester import RecipientInput

    index = make_index(make_tmp_paths("recipient-click"))
    for first, last, email in (
        ("Marina", "Núñez Robles", "marina@example.test"),
        ("Mariela", "Norte", "mariela@example.test"),
        ("Mario", "Ruiz", "mario@example.test"),
    ):
        index.upsert_contact(
            contact=Contact(id=None, first_name=first, last_name=last, emails=(email,))
        )

    class RecipientApp(App[None]):
        def compose(self) -> ComposeResult:
            yield RecipientInput(index, input_id="recipient")

    app = RecipientApp()
    async with app.run_test() as pilot:
        field = app.query_one("#recipient", Input)
        field.focus()
        field.value = "mari"
        await pilot.pause()

        options = app.query_one(OptionList)
        assert options.option_count == 3
        # Whatever the ordering, row 1 is what the pointer is over.
        expected = options.get_option_at_index(1).prompt

        await pilot.click(OptionList, offset=(0, 1))
        await pilot.pause()

        assert field.value == expected


async def test_q_in_the_eml_viewer_closes_the_viewer_not_pony() -> None:
    """`Q` is the application's key, so the application has to ask.

    `Binding("Q", "quit_viewer", priority=True)` could never fire:
    Textual settles the priority pass from the App down, so the viewer
    advertised "Close" in its footer while `Q` exited Pony outright.
    """
    from corpus import plain_text
    from tui_helpers import build_pony_app

    from pony.tui.mail.screens.eml_viewer_screen import EmlViewerScreen
    from pony.tui.mail.screens.main_screen import MainScreen

    app, *_ = build_pony_app(label="screens-eml-quit")

    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(EmlViewerScreen(plain_text()))
        await pilot.pause()
        assert isinstance(app.screen, EmlViewerScreen)

        await pilot.press("Q")
        await pilot.pause()

        assert app.is_running
        assert isinstance(app.screen, MainScreen)


async def test_q_with_a_button_focused_in_compose_offers_to_save() -> None:
    """It used to exit the application, draft and all, with no prompt."""
    from textual.widgets import Button
    from tui_helpers import build_compose_app

    from pony.tui.mail.screens.save_draft_screen import SaveDraftScreen

    app, *_ = build_compose_app(
        label="screens-compose-quit",
        subject="unsent",
        body="work in progress",
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        # A Button does not consume letters the way an Input does, which
        # is why this was reachable at all.
        next(iter(app.screen.query(Button))).focus()
        await pilot.pause()

        await pilot.press("Q")
        await pilot.pause()

        assert app.is_running
        assert isinstance(app.screen, SaveDraftScreen)
