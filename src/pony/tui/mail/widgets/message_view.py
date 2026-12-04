"""Message view panel — bottom-right pane showing the selected message."""

from __future__ import annotations

import logging
import webbrowser
from dataclasses import dataclass
from email.utils import getaddresses
from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.message import Message
from textual.widgets import Static

from pony.keys import key_for

from ....invitation import Invitation, extract_invitation
from ....mail.authentication import UNKNOWN_AUTHENTICATION, MessageAuthentication
from ....mail.browser_preview import serve_html
from ....mail.domain import FolderMessageSummary, FolderRef
from ....mail.keymap import MAIL_KEYMAP
from ....mail.message_export import listed_parts
from ....mail.message_renderer import (
    RenderedMessage,
    build_browser_html,
    fmt_size,
    render_message,
    save_every_attachment,
    save_one_attachment,
)
from ....mail.protocols import MirrorRepository
from ...terminal import suspend_for_external_program
from ..bindings import MESSAGE_BINDINGS

_log = logging.getLogger(__name__)


def _escape(text: str) -> str:
    """Escape text for Textual markup.

    Rich 14.x ``markup.escape`` only escapes ``[`` when followed by a
    tag-like pattern, but Textual's tokenizer treats *any* bare ``[`` as an
    open-tag opener.  A plain ``replace`` is the safe choice here.

    Control characters (especially ESC / \\x1b) are stripped so that a
    malicious email header cannot inject terminal escape sequences into
    the output stream.  Tab, newline and carriage-return are kept.
    """
    text = "".join(ch for ch in text if ch >= " " or ch in "\t\n\r")
    return text.replace("[", "\\[")


_FORMAT_RICH = {
    "B1": "[bold]",
    "B0": "[/bold]",
    "I1": "[italic]",
    "I0": "[/italic]",
    "U1": "[underline]",
    "U0": "[/underline]",
    "S1": "[strike]",
    "S0": "[/strike]",
}


def _render_body(body: str, links: tuple[tuple[str, str], ...]) -> str:
    """Convert a styled body string into Rich markup.

    Handles ``\\x00LINK:{idx}\\x00`` and ``\\x00LINK:{idx}:anchor text\\x00``
    (clickable link tokens) and ``\\x00B1\\x00`` / ``\\x00B0\\x00`` etc.
    (bold/italic/underline/strike).

    When the anchor carried words of its own they are drawn *inside* the
    click region, beside the token: the words are what a reader aims a
    mouse at, and while they sat outside it a click on them did nothing
    and only the token itself answered.
    """
    segments = body.split("\x00")
    parts: list[str] = []
    for seg in segments:
        if seg.startswith("LINK:"):
            number, _, anchor_text = seg[5:].partition(":")
            try:
                idx = int(number)
                kind, _ = links[idx]
            except (ValueError, IndexError):
                continue
            if kind == "web":
                action, token = "activate_link", "\\[🌐 ↗]"
            else:
                action, token = "compose_link", "\\[✉ ]"
            label = f"{_escape(anchor_text)} {token}" if anchor_text else token
            parts.append(f"[@click=\"screen.{action}('{idx}')\"]{label}[/]")
        elif seg in _FORMAT_RICH:
            parts.append(_FORMAT_RICH[seg])
        else:
            parts.append(_escape(seg))
    return "".join(parts)


class MessageViewPanel(VerticalScroll):
    """Scrollable message reader: header block, attachment list, body text.

    Arrow keys / Page-Up / Page-Down scroll within the message.
    ``n`` / ``p`` move to the next / previous message in the list.
    ``q`` closes the panel and returns focus to the message list.
    """

    BORDER_TITLE = "Message"

    # Set whenever a message is rendered; declared here so the property
    # below answers before the first one is loaded.
    _invitation: Invitation | None = None

    # Whether the open message is being read from its `text/html` part
    # (`W`).  Per message, cleared by every load: a plain part that is
    # not worth reading is a property of the sender who wrote it, not a
    # standing preference of the reader -- and for ordinary mail the
    # plain part is the better body, because the stripper cannot keep
    # the line structure or the quote markers that are already in it.
    _prefer_html: bool = False

    # The pane's own keys come from `pony.mail.keymap`'s MESSAGE surface, so
    # they reach the footer, both help screens and `/keymap.json`
    # instead of existing in this file alone.  The part accelerators
    # stay here: they are the one set the table would make unreadable
    # -- eleven of them differ only by the argument they carry, and the
    # action lives on the screen rather than on this widget -- and
    # `tests/test_keymap.py` names them as the exception rather than
    # letting a new hand-written binding in beside them.  `t` is part
    # `T`, the body as text, which is a part like any other.
    BINDINGS = [
        *MESSAGE_BINDINGS,
        Binding("0", "screen.open_attachment('0')", show=False),
        Binding("1", "screen.open_attachment('1')", show=False),
        Binding("2", "screen.open_attachment('2')", show=False),
        Binding("3", "screen.open_attachment('3')", show=False),
        Binding("4", "screen.open_attachment('4')", show=False),
        Binding("5", "screen.open_attachment('5')", show=False),
        Binding("6", "screen.open_attachment('6')", show=False),
        Binding("7", "screen.open_attachment('7')", show=False),
        Binding("8", "screen.open_attachment('8')", show=False),
        Binding("9", "screen.open_attachment('9')", show=False),
        Binding("ctrl+0", "screen.save_attachment('0')", show=False),
        Binding("ctrl+1", "screen.save_attachment('1')", show=False),
        Binding("ctrl+2", "screen.save_attachment('2')", show=False),
        Binding("ctrl+3", "screen.save_attachment('3')", show=False),
        Binding("ctrl+4", "screen.save_attachment('4')", show=False),
        Binding("ctrl+5", "screen.save_attachment('5')", show=False),
        Binding("ctrl+6", "screen.save_attachment('6')", show=False),
        Binding("ctrl+7", "screen.save_attachment('7')", show=False),
        Binding("ctrl+8", "screen.save_attachment('8')", show=False),
        Binding("ctrl+9", "screen.save_attachment('9')", show=False),
        Binding("t", "screen.open_attachment('T')", show=False),
        Binding("ctrl+t", "screen.save_attachment('T')", show=False),
    ]

    @dataclass
    class CloseRequested(Message):
        """Posted when the user presses q to dismiss the message view."""

    @dataclass
    class NextRequested(Message):
        """Posted when the user presses n to advance to the next message."""

    @dataclass
    class PrevRequested(Message):
        """Posted when the user presses p to go back to the previous message."""

    @dataclass
    class NextUnreadRequested(Message):
        """Posted when space/page-down is pressed at the bottom of the message."""

    def compose(self) -> ComposeResult:
        yield Static("", id="content")

    def action_close_message(self) -> None:
        self.post_message(self.CloseRequested())

    def action_next_message(self) -> None:
        self.post_message(self.NextRequested())

    def action_prev_message(self) -> None:
        self.post_message(self.PrevRequested())

    def action_page_down_or_next(self) -> None:
        if self.scroll_y >= self.max_scroll_y:
            self.post_message(self.NextUnreadRequested())
        else:
            self.scroll_page_down(animate=False)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def load_message(
        self,
        summary: FolderMessageSummary,
        mirror: MirrorRepository,
    ) -> None:
        """Fetch raw bytes from the mirror and render the message."""
        self._rendered: RenderedMessage | None = None
        self._prefer_html = False
        try:
            raw = mirror.get_message_bytes(
                folder=FolderRef(
                    account_name=summary.message_ref.account_name,
                    folder_name=summary.message_ref.folder_name,
                ),
                storage_key=summary.storage_key,
                message_id=summary.message_id,
            )
        except KeyError:
            # The row points at a mirror file that is no longer on disk.
            # `pony doctor` reports that as a stale index row and
            # `pony rescan` reconciles it, so say so instead of showing
            # the user a KeyError — and log it without a traceback,
            # since the reader re-renders the row on every keypress.
            _log.warning(
                "No mirror file for %s (storage_key=%r)",
                summary.message_ref,
                summary.storage_key,
            )
            self._set_content(
                _escape(
                    "(the local copy of this message is missing from the "
                    "mirror — run `pony rescan` to reconcile the index with "
                    "the mirror, then sync to fetch it again)"
                )
            )
            return
        except Exception as exc:  # noqa: BLE001
            _log.exception("load_message failed for %s", summary.message_ref)
            msg = f"(could not load message: {type(exc).__name__}: {exc})"
            self._set_content(_escape(msg))
            return
        self._show(render_message(raw))

    def load_bytes(self, raw: bytes) -> None:
        """Render a message from raw RFC 5322 bytes (no mirror lookup needed)."""
        self._prefer_html = False
        self._show(render_message(raw))

    def _show(self, rendered: RenderedMessage) -> None:
        """Draw *rendered*, from the top, and label which part it came from."""
        self._rendered = rendered
        self._set_content(self._build_markup(rendered))
        self.border_subtitle = "HTML part" if self._prefer_html else ""
        self.scroll_home(animate=False)

    def show_html_part(self) -> bool | None:
        """Read the open message from its ``text/html`` part, or back again.

        Returns whether the HTML part is now what is shown, or ``None``
        when there is nothing to show from it: no message open, or a
        message with no such part.  A reader pressing the key on a
        message that has only plain text has to be told so -- otherwise
        the key looks broken on exactly the messages it cannot help.
        """
        if self._rendered is None or not self._rendered.has_html:
            return None
        self._prefer_html = not self._prefer_html
        self._show(
            render_message(self._rendered.raw_bytes, prefer_html=self._prefer_html)
        )
        return self._prefer_html

    def clear(self) -> None:
        self._rendered = None
        self._invitation = None
        self._prefer_html = False
        self.border_subtitle = ""
        self._set_content("")

    @property
    def authentication(self) -> MessageAuthentication:
        """What the receiving server said about the open message's sender."""
        if self._rendered is None:
            return UNKNOWN_AUTHENTICATION
        return self._rendered.authentication

    @property
    def invitation(self) -> Invitation | None:
        """The meeting invitation on the open message, if it carries one."""
        return self._invitation

    def open_in_browser(self) -> None:
        """Serve the message as a page of its own and open it.

        The document goes out over loopback rather than into a temporary
        file, so no part of the message is written to the disk and the
        browser applies the same headers the web front end sends with
        it.  See :mod:`pony.mail.browser_preview`.
        """
        if self._rendered is None:
            return
        html = build_browser_html(self._rendered.raw_bytes)
        try:
            url = serve_html(html)
        except OSError as exc:
            self.app.notify(  # pyright: ignore[reportUnknownMemberType]
                f"Could not open the browser view: {exc}", severity="error"
            )
            return
        # A browser may itself be a terminal application.  Suspend Textual so
        # it restores terminal modes (including mouse reporting) afterwards.
        with suspend_for_external_program(self.app):
            webbrowser.open(url)

    @property
    def attachment_count(self) -> int:
        """Number of attachments on the currently-loaded message."""
        if self._rendered is None:
            return 0
        return len(self._rendered.attachments)

    @property
    def raw_bytes(self) -> bytes | None:
        """Raw RFC 5322 bytes of the currently-loaded message, or None."""
        if self._rendered is None:
            return None
        return self._rendered.raw_bytes

    def save_attachment(self, index: int, dest_dir: Path) -> str | None:
        """Save attachment *index* (1-based) to *dest_dir*.

        Returns the saved filename (may differ from the original if a file
        with that name already existed).  Returns *None* when the index is
        out of range.  Raises ``OSError`` on write failure.
        """
        if self._rendered is None:
            return None
        return save_one_attachment(self._rendered.raw_bytes, index, dest_dir)

    def save_all_attachments(self, dest_dir: Path) -> list[str]:
        """Save all attachments to *dest_dir*."""
        if self._rendered is None:
            return []
        return save_every_attachment(self._rendered.raw_bytes, dest_dir)

    def header_address(self, idx: int) -> tuple[str, str] | None:
        """Return the (display_name, email) pair at *idx*, or None if out of range."""
        try:
            return self._header_addresses[idx]
        except (AttributeError, IndexError):
            return None

    def body_link(self, idx: int) -> tuple[str, str] | None:
        """Return the (kind, target) pair at *idx*, or None if out of range."""
        try:
            return self._body_links[idx]
        except (AttributeError, IndexError):
            return None

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _set_content(self, text: str) -> None:
        self.query_one("#content", Static).update(text)

    def _addr_field(self, label: str, header_str: str) -> str | None:
        pairs = [(d, a) for d, a in getaddresses([header_str]) if a]
        if not pairs:
            return None
        parts: list[str] = []
        for raw_display, addr in pairs:
            display = raw_display.strip().strip("\"'")
            idx = len(self._header_addresses)
            self._header_addresses.append((display, addr))
            shown = _escape(f"{display} <{addr}>" if display else addr)
            parts.append(
                f"[@click=\"screen.compose_address('{idx}')\"]{shown}[/]"
                f"[@click=\"screen.harvest_contact('{idx}')\"] (+)[/]"
            )
        return label + ", ".join(parts)

    def _build_markup(self, r: RenderedMessage) -> str:
        self._header_addresses: list[tuple[str, str]] = []
        self._body_links = r.links
        self._invitation = extract_invitation(r.raw_bytes)
        lines: list[str] = []

        for label, header in (
            ("From:    ", r.from_),
            ("To:      ", r.to),
            ("Cc:      ", r.cc),
        ):
            line = self._addr_field(label, header)
            if line is None:
                continue
            if header is r.from_:
                # One character, because a header area is for reading the
                # message's own headers.  What the padlock means needs a
                # sentence, so it is a sentence away: see SenderCheckScreen.
                click = '[@click="screen.show_sender_check()"]'
                line += f"  {click}{r.authentication.icon}[/]"
            lines.append(line)
        lines.append(f"Date:    {_escape(r.date)}")
        lines.append(f"Subject: {_escape(r.subject)}")

        if r.attachments:
            # Numbered as `pony.mail.message_export` numbers them, so the
            # digit that opens a part is the one beside it here and the
            # one typed at the `S` prompt.  The message itself and its
            # text are parts 0 and T and are reachable by name, but
            # they are not listed: every message has them.
            lines.append("")
            lines.append("Parts:")
            for part in listed_parts(r):
                name = _escape(part.filename)
                link = f"[@click=\"screen.open_attachment('{part.key}')\"]"
                lines.append(
                    f"  [{part.key}] {link}{name}[/]"
                    f"  {_escape(part.content_type)}"
                    f"  ({fmt_size(part.size_bytes)})"
                )

        if self._invitation is not None:
            lines.append("")
            lines.extend(_invitation_lines(self._invitation))

        lines.append("─" * 60)
        lines.append("")
        lines.append(_render_body(r.styled_body or r.body, r.links))

        return "\n".join(lines)


def _invitation_lines(invitation: Invitation) -> list[str]:
    """The invitation block shown above the body.

    Says what is proposed and which key answers it, so an invitation is
    recognisable without opening the calendar part by hand.
    """
    lines = [f"[bold]{_escape(invitation.describe()[0])}[/bold]"]
    lines += [f"  {_escape(line)}" for line in invitation.describe()[1:]]
    # The key comes from the table rather than from this sentence: the
    # letter was typed in here, so moving `respond_invitation` would
    # have left the block telling the user to press a key that does
    # nothing -- which is what happened to the composer's cheatsheet.
    key = key_for(MAIL_KEYMAP, "respond_invitation")
    if key and invitation.is_request:
        lines.append(f"  [dim]{key} — accept, decline or add to the calendar[/dim]")
    elif key and invitation.is_cancellation:
        lines.append(f"  [dim]{key} — remove it from the calendar[/dim]")
    return lines
