"""Render RFC 5322 message bytes for display in the TUI.

Public surface:
- ``RenderedMessage``  — plain-text body + attachment metadata
- ``render_message``   — parse raw bytes → RenderedMessage
"""

from __future__ import annotations

import base64
import email
import email.policy
import html as _html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from email.message import EmailMessage, Message
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path, PurePath, PureWindowsPath

from .authentication import (
    UNKNOWN_AUTHENTICATION,
    MessageAuthentication,
    parse_authentication,
)
from .flowed import unflow
from .html_islands import strip_html_islands
from .html_sanitize import strip_invisible_blocks

# Used by build_browser_html() to carry the original email's <style> blocks
# into the self-contained view so the browser renders with the same styling.
_STYLE_BLOCK_RE = re.compile(
    r"<style[^>]*>.*?</style>",
    re.IGNORECASE | re.DOTALL,
)

# Detects whether a string looks like a URL (used to decide if anchor text is
# human-readable or just the URL itself duplicated as link text).
_IS_URL_RE = re.compile(r"^https?://|^mailto:", re.IGNORECASE)

# Collapses runs of whitespace to a single space (HTML text normalization).
_WHITESPACE_RE = re.compile(r"\s+")

# One already-injected sentinel, from its opening NUL to its closing one.
# NUL reaches the body from nowhere else: `handle_data` strips it out of
# the message's own text.
_SENTINEL_RE = re.compile(r"\x00[^\x00]*\x00")

# Matches plain-text link patterns in order of specificity to avoid overlap.
_PLAIN_LINK_RE = re.compile(
    # <https://…>  angle-bracketed web URL, which may be broken across
    # lines: RFC 3986 Appendix C has a reader drop the whitespace a
    # wrapping sender put inside the brackets.
    r"<(https?://[^\s<>]+(?:[ \t]*\r?\n[ \t]*[^\s<>]+)*)>"
    r"|<(mailto:[^>\s]+)>"  # <mailto:…>   angle-bracketed address
    r"|(https?://[^\s<>\"')\]]+)"  # bare web URL
    r"|(mailto:[^\s<>\"')\]]+)",  # bare mailto:
    re.IGNORECASE,
)

# A bare web URL that ends a line, and the run that opens the next one.
# The second is a candidate continuation of the first; see
# `_rejoin_wrapped_urls` for when it is taken as one.
_LINE_END_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+(?=\r?\n)", re.IGNORECASE)
_CONTINUATION_RE = re.compile(r"\r?\n([^\s<>\"')\]]+)")

# Inline-format sentinel IDs used in styled_body.  One letter (B=bold, I=italic,
# U=underline, S=strikethrough) + digit 1 (open) or 0 (close).
_FORMAT_IDS = frozenset(("B1", "B0", "I1", "I0", "U1", "U0", "S1", "S0"))

# Characters that are forbidden in cross-platform filenames.
_UNSAFE_FILENAME_CHARS_RE = re.compile(r'[/\\<>:"|?*\x00-\x1f]')

# Synthesized filenames for inline parts that carry no filename header.
_INLINE_ATTACHMENT_FILENAMES: dict[str, str] = {
    "text/calendar": "invite.ics",
    "text/vcard": "contact.vcf",
    "text/x-vcard": "contact.vcf",
    "application/ics": "invite.ics",
}


# Most filesystems cap a single path component at 255 bytes.
_FILENAME_MAX = 255

# Names Windows resolves to a device rather than to a file, whatever the
# extension: writing "NUL.txt" writes to the null device.
_RESERVED_DEVICE_STEMS: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{digit}" for digit in "123456789"}
    | {f"LPT{digit}" for digit in "123456789"}
)


def is_attachment_part(part: EmailMessage) -> bool:
    """True when *part* is an attachment rather than message body.

    The numbering this produces is the contract the whole app exposes:
    the ``[1]`` shown in the reader is what ``pony message attachment 1``
    writes and what the MCP ``get_attachment`` tool returns.  Three MIME
    walks used to answer this question independently and the browser /
    PDF export answered it differently — an inline part carrying a
    filename was renamed, dropped, or promoted to *body*, so ``w`` could
    show different text than the pane it was opened from.

    A part counts as an attachment when it says so, or when it carries a
    filename (a sender who names a part means it to be saveable), or
    when it is neither plain text nor HTML and so cannot be body.
    """
    if part.get_content_maintype() == "multipart":
        return False
    if (part.get_content_disposition() or "") == "attachment":
        return True
    if part.get_filename():
        return True
    return part.get_content_type() not in ("text/plain", "text/html")


def attachment_display_name(part: EmailMessage) -> str:
    """The name shown for an attachment part, and used when saving it.

    A sender-supplied filename wins.  Without one, a part that declares
    itself an attachment is honestly ``(unnamed)``; a part that is an
    attachment only because it is not text gets a synthesized name from
    its type, so ``text/calendar`` reads as ``invite.ics`` rather than
    as nothing.
    """
    name = part.get_filename()
    if name:
        return name
    if (part.get_content_disposition() or "") == "attachment":
        return "(unnamed)"
    content_type = part.get_content_type()
    subtype = content_type.split("/")[-1] if "/" in content_type else content_type
    return _INLINE_ATTACHMENT_FILENAMES.get(content_type, f"attachment.{subtype}")


# How long a subject may be in a proposed filename, in characters.
_SLUG_MAX = 50

# What a slug may hold: word characters, a hyphen, a dot.
_SLUG_UNSAFE_RE = re.compile(r"[^\w\-.]")


def subject_slug(subject: str) -> str:
    """A subject line as the readable middle of a filename.

    Lower case, hyphens for spaces, nothing a filesystem or a shell has
    to be told about, and no ``..`` that could act as a parent
    directory.  Distinct from :func:`_safe_filename_stem`, which keeps
    the text as it was written, and from
    :func:`safe_attachment_filename`, which cleans a name the sender
    chose and must keep its extension.
    """
    slug = _SLUG_UNSAFE_RE.sub("", subject.lower().replace(" ", "-"))
    # Collapse multi-dot runs so `..` cannot act as a parent reference.
    slug = re.sub(r"\.{2,}", ".", slug)
    return slug[:_SLUG_MAX] or "message"


def proposed_filename(rendered: RenderedMessage, *, suffix: str) -> str:
    """What to call a file holding *rendered*: ``<date>_<subject><suffix>``.

    The proposal both front ends make when a message is saved: the
    terminal offers it in the save dialog as ``.md``, the browser puts
    it in the ``Content-Disposition`` of the raw download as ``.eml``.
    It lived in the save dialog's module, which is why the browser
    offered every message as ``message.eml`` -- three saved messages
    and the names were the browser's own numbering.
    """
    slug = subject_slug(rendered.subject) if rendered.subject else "message"
    stamp = ""
    if rendered.date:
        try:
            stamp = parsedate_to_datetime(rendered.date).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            stamp = ""
    return f"{stamp}_{slug}{suffix}" if stamp else f"{slug}{suffix}"


def proposed_attachment_filename(filename: str, index: int) -> str:
    """A sanitized attachment name, or a numeric fallback."""
    safe = safe_attachment_filename(filename) if filename else ""
    return safe or f"attachment-{index}"


def _safe_filename_stem(text: str, fallback: str = "message") -> str:
    """Sanitize arbitrary *text* for use as a filename stem.

    For turning a subject line into part of a name.  Distinct from
    :func:`safe_attachment_filename`, which cleans a name the sender
    already chose and must preserve its extension.
    """
    stem = _UNSAFE_FILENAME_CHARS_RE.sub("_", text).strip(". ")
    return stem[:80] if stem else fallback


def safe_attachment_filename(filename: str, *, fallback: str = "attachment") -> str:
    """Reduce a sender-supplied filename to a safe, bare filename.

    ``Content-Disposition`` filenames are chosen by whoever sent the
    message, so they are untrusted input to every code path that writes
    one to disk.  Every caller needs all of the following, which is why
    this lives in one place:

    - drop any directory component, under either platform's convention,
      so the name cannot steer a write out of the directory the caller
      picked;
    - replace characters that are illegal or dangerous in a filename on
      some supported platform (Windows rejects ``<>:"|?*``);
    - refuse names that are empty or only dots, which would otherwise
      resolve to the destination directory itself;
    - escape the names Windows resolves to a device rather than a file;
    - strip the trailing dots and spaces Windows drops silently, so two
      names cannot become one file;
    - cap the length in bytes, which is what a filesystem counts, while
      keeping the extension.
    """
    # PureWindowsPath, not Path: of the two conventions it is the
    # stricter, so a directory separator or a drive is removed here no
    # matter which platform is running.  ``Path("C:\\x").name`` on Linux
    # is the whole string.
    bare = PureWindowsPath(filename).name
    name = _UNSAFE_FILENAME_CHARS_RE.sub("_", bare).strip()
    # Windows discards trailing dots and spaces when it opens a file, so
    # "report.pdf." and "report.pdf" are two names to us and one name to
    # the filesystem -- which is how a save could overwrite a file that
    # unique_destination had just checked for.
    name = name.rstrip(". ")
    if not name:
        return fallback
    component = PureWindowsPath(name)
    stem, suffix = component.stem, component.suffix
    # Windows reads the device name up to the *first* dot, so "aux.tar.gz"
    # is the AUX device even though its stem is "aux.tar".
    if name.partition(".")[0].upper() in _RESERVED_DEVICE_STEMS:
        name, stem = f"_{name}", f"_{stem}"
    if len(name.encode("utf-8")) <= _FILENAME_MAX:
        return name
    # The cap is a byte count, not a character count, so a name in a
    # non-Latin script hits it well before 255 characters.  Spend the
    # budget on the stem and keep the extension, which is what tells the
    # desktop how to open the file.
    budget = _FILENAME_MAX - len(suffix.encode("utf-8"))
    if budget <= 0:
        return _truncate_utf8(name, _FILENAME_MAX)
    return _truncate_utf8(stem, budget) + suffix


def _truncate_utf8(text: str, limit: int) -> str:
    """Longest prefix of *text* that fits in *limit* UTF-8 bytes."""
    return text.encode("utf-8")[:limit].decode("utf-8", "ignore")


def unique_destination(
    dest_dir: Path,
    filename: str,
    *,
    fallback: str = "attachment",
) -> Path:
    """Return a path under *dest_dir* that does not overwrite anything.

    The name is sanitized first (see :func:`safe_attachment_filename`),
    then ``-1``, ``-2``… is inserted before the extension until the path
    is free.  Saving the same attachment twice yields two files rather
    than one silently replaced.
    """
    safe = safe_attachment_filename(filename, fallback=fallback)
    candidate = dest_dir / safe
    if not candidate.exists():
        return candidate
    component = PurePath(safe)
    stem, suffix = component.stem, component.suffix
    n = 1
    while True:
        candidate = dest_dir / f"{stem}-{n}{suffix}"
        if not candidate.exists():
            return candidate
        n += 1


@dataclass(frozen=True, slots=True)
class AttachmentInfo:
    """Metadata for one attachment part."""

    index: int  # 1-based display number
    filename: str
    content_type: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class AttachmentPayload:
    """Extracted attachment: metadata plus raw decoded bytes."""

    filename: str
    content_type: str
    size_bytes: int
    data: bytes


@dataclass(frozen=True, slots=True)
class RenderedMessage:
    """Everything the message view needs to display one message."""

    subject: str
    from_: str
    to: str
    cc: str
    date: str
    body: str  # plain text: URLs as text, no NUL characters — for CLI / MCP / quoting
    attachments: tuple[AttachmentInfo, ...]
    raw_bytes: bytes  # kept for W (open in browser)
    links: tuple[tuple[str, str], ...] = ()  # (kind, target): kind="web"|"mail"
    # body with \x00LINK:N\x00 (or \x00LINK:N:anchor text\x00) + format
    # sentinels, for a front end to render as links and emphasis
    styled_body: str = ""
    # Threading identity (RFC 5322 s3.6.4).  Carried so a reply can chain
    # itself to this message; empty when the sender omitted the header.
    message_id: str = ""
    references: str = ""
    # What the receiving server said about who sent it, read off its
    # `Authentication-Results` header.  Both front ends and the printed
    # page show the same verdict, so it is decided once, here.
    authentication: MessageAuthentication = UNKNOWN_AUTHENTICATION
    # Whether the message carries a `text/html` part of its own, whichever
    # part this body came from.  It is what tells a reader offering
    # `prefer_html` whether there is anything to offer: a message with no
    # markup in it would answer the key with the body it is already
    # showing, and saying so is better than appearing to do nothing.
    has_html: bool = False


def render_message(raw_bytes: bytes, *, prefer_html: bool = False) -> RenderedMessage:
    """Parse *raw_bytes* and return a ``RenderedMessage`` ready for display.

    *prefer_html* reads the body from the ``text/html`` part even when
    the message carries a plain-text one.  Senders exist whose plain
    part is not the message: a stub telling the reader to use an
    HTML-capable client, a single tracking line, or the markup itself
    pasted in as source.  There is nothing to repair in such a part, and
    the HTML beside it is the message the sender wrote.

    It is a reader's override and not a heuristic.  Nothing decides this
    automatically, because the plain part is the better body whenever it
    is a real one -- it keeps the sender's line structure and its quote
    markers, which the stripper cannot preserve -- and a rule that
    guessed wrong would spoil the common case to rescue the rare one.
    See :mod:`pony.mail.html_islands` for what *is* decided
    automatically: markup pasted into an otherwise plain body, read
    where it stands.
    """
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)

    subject = _header(msg, "Subject")
    from_ = _header(msg, "From")
    to = _header(msg, "To")
    cc = _header(msg, "Cc")
    date = _header(msg, "Date")

    body, styled_body, links, attachments, has_html = _extract_body_and_attachments(
        msg, prefer_html=prefer_html
    )

    return RenderedMessage(
        subject=subject,
        from_=from_,
        to=to,
        cc=cc,
        date=date,
        body=body,
        attachments=tuple(attachments),
        raw_bytes=raw_bytes,
        links=tuple(links),
        styled_body=styled_body,
        message_id=_header(msg, "Message-ID"),
        references=_header(msg, "References"),
        authentication=parse_authentication(msg),
        has_html=has_html,
    )


def render_message_markdown(rendered: RenderedMessage) -> str:
    """Format a :class:`RenderedMessage` as a Markdown document for saving.

    The header block uses ``**Field:** value`` notation.  The body comes
    from :func:`render_message` (plain text, HTML stripped via the existing
    ``_HTMLStripper`` pipeline — no extra dependency).  Attachments are
    listed in a fenced section at the end.
    """
    lines: list[str] = []
    if rendered.from_:
        lines.append(f"**From:** {rendered.from_}")
    if rendered.to:
        lines.append(f"**To:** {rendered.to}")
    if rendered.cc:
        lines.append(f"**Cc:** {rendered.cc}")
    if rendered.subject:
        lines.append(f"**Subject:** {rendered.subject}")
    if rendered.date:
        lines.append(f"**Date:** {rendered.date}")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(rendered.body)
    if rendered.attachments:
        lines.append("")
        lines.append("---")
        lines.append("")
        lines.append("## Attachments")
        for att in rendered.attachments:
            lines.append(f"- {att.filename} ({att.content_type}, {att.size_bytes:,} B)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _header(msg: EmailMessage, name: str) -> str:
    value = msg.get(name, "")
    return str(value).strip()


def _param(part: Message, name: str) -> str:
    """One Content-Type parameter as a string, empty when absent.

    ``get_param`` answers a ``(charset, language, value)`` tuple for a
    parameter encoded per RFC 2231, and a bare string otherwise, so a
    caller that compares the result to a word has to narrow it first.
    """
    value = part.get_param(name)
    if isinstance(value, tuple):
        return str(value[2])
    return "" if value is None else str(value)


@dataclass(frozen=True, slots=True)
class BodySegment:
    """One run of a styled body.

    ``kind`` is ``"text"`` (``text`` is what to show), ``"link"``
    (``index``, ``link_kind`` and ``target`` say where it goes, and
    ``text`` is the anchor's own words when it had any that were not
    just the target again) or
    ``"format"`` (``format_id`` is one of ``B1``/``B0``/``I1``/``I0``/
    ``U1``/``U0``/``S1``/``S0``: bold, italic, underline, strike, on
    and off).

    The sentinel grammar is the renderer's, so reading it is too: a
    front end decides what a link or a bold run *looks* like, not where
    one begins.  Both of them used to split on NUL themselves, and the
    browser skipped the format sentinels and re-found the links with a
    regex of its own.
    """

    kind: str
    text: str = ""
    index: int = -1
    link_kind: str = ""
    target: str = ""
    format_id: str = ""


def parse_styled_body(
    body: str,
    links: Sequence[tuple[str, str]],
) -> tuple[BodySegment, ...]:
    """*body* as a sequence of text, link and format runs."""
    segments: list[BodySegment] = []
    for piece in body.split("\x00"):
        if piece.startswith("LINK:"):
            number, _, anchor_text = piece[5:].partition(":")
            try:
                index = int(number)
                kind, target = links[index]
            except (ValueError, IndexError):
                continue
            segments.append(
                BodySegment(
                    kind="link",
                    text=anchor_text,
                    index=index,
                    link_kind=kind,
                    target=target,
                ),
            )
        elif piece in _FORMAT_IDS:
            segments.append(BodySegment(kind="format", format_id=piece))
        elif piece:
            segments.append(BodySegment(kind="text", text=piece))
    return tuple(segments)


def _sentinels_to_plain(text: str, links: list[tuple[str, str]]) -> str:
    """Expand NUL sentinels to plain-text equivalents.

    ``\\x00LINK:N\\x00`` → the link target URL or e-mail address, and
    ``\\x00LINK:N:text\\x00`` → that anchor's words followed by it, which
    is what the two of them read as before the words moved inside the
    sentinel.
    ``\\x00B1\\x00`` / ``\\x00B0\\x00`` etc. (format sentinels) → removed.
    The result contains no NUL characters and is safe for CLI, MCP, and quoting.
    """
    segments = text.split("\x00")
    parts: list[str] = []
    for seg in segments:
        if seg.startswith("LINK:"):
            number, _, anchor_text = seg[5:].partition(":")
            try:
                idx = int(number)
                _kind, target = links[idx]
            except (ValueError, IndexError):
                pass
            else:
                parts.append(f"{anchor_text} {target}" if anchor_text else target)
        elif seg in _FORMAT_IDS:
            pass  # format sentinel — omit from plain output
        else:
            parts.append(seg)
    return "".join(parts)


def _extract_body_and_attachments(
    msg: EmailMessage,
    *,
    prefer_html: bool = False,
) -> tuple[str, str, list[tuple[str, str]], list[AttachmentInfo], bool]:
    """Walk the MIME tree and collect the best plain-text body + attachments.

    ``message/rfc822`` parts (attached emails) are rendered as a header
    block separator in the body and listed as named attachments.  Their
    inner text and attachments are included naturally by the walk.

    With *prefer_html*, the ``text/html`` part is read as the body even
    where there is a plain one; see :func:`render_message`.  The last
    element of the result says whether the message had such a part at
    all, which is how a front end knows the override has anything to
    offer.
    """
    body_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[AttachmentInfo] = []
    has_html = False
    attach_index = 1
    # Track which parts are inside a message/rfc822 so we can skip
    # collecting HTML for inner messages (we already get their plain text).
    in_nested = 0

    # The message's own HTML alternative, kept even when the plain part
    # is the body: its links are what a URL the plain part's sender
    # wrapped across lines is rejoined against.
    alternative_html: list[str] = []

    for part in msg.walk():
        content_type = part.get_content_type()

        # Detect attached emails and render a header separator.
        if content_type == "message/rfc822":
            inner = part.get_payload()
            if isinstance(inner, list) and len(inner) > 0:
                inner_msg = inner[0]
            else:
                inner_msg = inner
            if isinstance(inner_msg, EmailMessage):
                subj = _header(inner_msg, "Subject") or "(no subject)"
                frm = _header(inner_msg, "From")
                date = _header(inner_msg, "Date")
                sep = f"\n{'─' * 60}\n  Attached email: {subj}\n  From: {frm}\n"
                if date:
                    sep += f"  Date: {date}\n"
                sep += f"{'─' * 60}\n"
                body_parts.append(sep)

                # List the attached email itself as an attachment.
                raw = inner_msg.as_bytes()
                attachments.append(
                    AttachmentInfo(
                        index=attach_index,
                        filename=f"{_safe_filename_stem(subj)}.eml",
                        content_type="message/rfc822",
                        size_bytes=len(raw),
                    )
                )
                attach_index += 1
            in_nested += 1
            continue

        # Skip multipart containers — we process their children.
        if part.get_content_maintype() == "multipart":
            continue

        if is_attachment_part(part):
            payload = part.get_payload(decode=True)
            size = len(payload) if isinstance(payload, bytes) else 0
            attachments.append(
                AttachmentInfo(
                    index=attach_index,
                    filename=attachment_display_name(part),
                    content_type=content_type,
                    size_bytes=size,
                )
            )
            attach_index += 1
            continue

        if content_type == "text/plain":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                charset = part.get_content_charset() or "utf-8"
                text = payload.decode(charset, errors="replace").replace("\x00", "")
                if _param(part, "format").lower() == "flowed":
                    # The sender wrapped its own paragraphs and marked
                    # every break it made; rejoin them so the reader
                    # wraps to its own width instead of the sender's.
                    text = unflow(text, delsp=_param(part, "delsp").lower() == "yes")
                body_parts.append(text)

        elif content_type == "text/html" and not in_nested:
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                has_html = True
                # Collected as the body when there is no plain text at
                # all, or when the reader asked for this part by name.  A
                # mislabelled plain part no longer needs this as an
                # alternative to fall back on: its markup is read where
                # it stands, island by island, so the two parts do not
                # compete to be the body.  An *empty* plain part is a
                # different matter, and `prefer_html` is how a reader
                # says so.
                charset = part.get_content_charset() or "utf-8"
                html = payload.decode(charset, errors="replace")
                if prefer_html or not body_parts:
                    html_parts.append(html)
                else:
                    alternative_html.append(html)

    links: list[tuple[str, str]] = []
    if html_parts and (prefer_html or not body_parts):
        styled_raw, links = _strip_html("\n".join(html_parts))
        styled_body = _inject_plaintext_links(styled_raw, links)
        body = _sentinels_to_plain(styled_body, links)
    elif body_parts:
        # Plain text, with any island of pasted HTML in it read as HTML
        # where it stands.  The decision is per island, so a message
        # that is prose and quoted replies with a signature block at the
        # bottom keeps its line structure, its `>` markers and the
        # sender's alignment, and only the block is stripped.  A part
        # that is markup from end to end becomes one island and is read
        # as HTML entire, which is the same answer as handing it to the
        # stripper whole.
        styled_raw = strip_html_islands("\n".join(body_parts), _strip_html, links)
        known_urls = frozenset(
            target
            for html in alternative_html
            for kind, target in _strip_html(html)[1]
            if kind == "web"
        )
        styled_body = _inject_plaintext_links(styled_raw, links, known_urls)
        body = _sentinels_to_plain(styled_body, links)
    else:
        body = styled_body = "(no readable content)"

    return body, styled_body, links, attachments, has_html


# `white-space: pre`, `pre-wrap` and `pre-line` all keep the newlines a
# browser would otherwise collapse.  Pony's own replies carry `pre-wrap`,
# and so does every other client's quoted code.
_PRE_STYLE_RE = re.compile(r"white-space\s*:\s*pre", re.IGNORECASE)


class _HTMLStripper(HTMLParser):
    """Minimal tag stripper that preserves line structure.

    Anchor tags are intercepted: ``<a href="URL">text</a>`` is replaced by
    either ``\x00LINK:{n}:text\x00`` (when the anchor text is human-readable)
    or ``\x00LINK:{n}\x00`` alone (when it is empty or duplicates the URL).
    Collected links are available via ``links()``.
    """

    # Paragraph-level: flush with blank separator on both start and end tags.
    _PARA_TAGS = frozenset(("p", "div", "h1", "h2", "h3", "h4", "ul", "ol", "table"))
    # Void/self-closing line break: flush only on start tag.
    # HTMLParser fires handle_endtag for <br /> too; we intentionally ignore it
    # so that a single <br> does not produce a spurious blank separator.
    _BR_TAGS = frozenset(("br",))
    # Container items: flush only on end tag so that adjacent <li>/<tr> tags
    # separated by whitespace do not insert blank lines between items.
    _END_ONLY_TAGS = frozenset(("li", "tr"))
    _BLOCK_TAGS = _PARA_TAGS | _BR_TAGS | _END_ONLY_TAGS
    # A quoted level.  Text marks a quote with `>` per level; HTML marks
    # it with an element, and the reader has to turn one into the other.
    # Without this a quoted HTML message arrives in the terminal with no
    # markers at all -- and a reply quotes *that*, which is how a thread
    # comes to read as one undifferentiated wall.
    _QUOTE_TAGS = frozenset(("blockquote",))

    # Inline formatting tags → sentinel letter used in \x00{letter}{1|0}\x00.
    _FORMAT_TAG_MAP: dict[str, str] = {
        "b": "B",
        "strong": "B",
        "i": "I",
        "em": "I",
        "u": "U",
        "s": "S",
        "del": "S",
        "strike": "S",
    }

    def __init__(self) -> None:
        super().__init__()
        self._lines: list[str] = []
        self._current: list[str] = []
        self._quote_depth = 0
        # Tags that opened a pre-formatted context, innermost last.  An
        # end tag closes one only when it matches the tag that opened
        # it, so mismatched nesting degrades to collapsed whitespace --
        # what every element did before this existed -- rather than
        # leaking preformatting into the rest of the message.
        self._pre_tags: list[str] = []
        self._links: list[tuple[str, str]] = []
        self._in_anchor = False
        self._anchor_kind = ""
        self._anchor_target = ""
        self._anchor_text: list[str] = []
        self._format_depth: dict[str, int] = {"B": 0, "I": 0, "U": 0, "S": 0}

    def handle_data(self, data: str) -> None:
        # Normalize whitespace like a browser: collapse runs (incl. newlines from
        # HTML source line-wrapping) to a single space.  Strip NUL bytes so that
        # &#0; entities cannot inject internal format sentinels.
        if self._pre_tags and not self._in_anchor:
            # Inside `<pre>` or `white-space:pre*`, a newline *is* a line
            # break and leading spaces are the shape of the text -- an
            # indented quote, a table, a snippet of code.  Collapsing them
            # is what turned a quoted function body into one long line.
            chunks = data.replace("\x00", "").split("\n")
            self._current.append(chunks[0])
            for chunk in chunks[1:]:
                self._emit_literal_line()
                self._current.append(chunk)
            return
        normalized = _WHITESPACE_RE.sub(" ", data).replace("\x00", "")
        if self._in_anchor:
            self._anchor_text.append(normalized)
        else:
            self._current.append(normalized)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = dict(attrs)
        if tag in self._QUOTE_TAGS:
            self._flush(paragraph=True)
            self._quote_depth += 1
        if tag == "pre" or _PRE_STYLE_RE.search(attr_dict.get("style") or ""):
            self._flush(paragraph=True)
            self._pre_tags.append(tag)
        elif self._pre_tags and tag in self._BR_TAGS:
            # A `<br>` inside preformatted text ends the line without
            # giving up its indentation, which `_flush` would strip.
            self._emit_literal_line()
        elif tag in self._PARA_TAGS:
            self._flush(paragraph=True)
        elif tag in self._BR_TAGS:
            self._flush(add_blank_if_empty=True)
        # _END_ONLY_TAGS: no flush on start tag
        if tag == "a":
            href = (attr_dict.get("href") or "").strip()
            # Case-folded, like the `mailto:` arm below and the three
            # other spellings of this test in this module: RFC 3986
            # §3.1 makes a scheme case-insensitive, and
            # `<a href="HTTP://x.test">` lost its link silently.
            if href.lower().startswith(("http://", "https://")):
                self._in_anchor = True
                self._anchor_kind = "web"
                self._anchor_target = href
                self._anchor_text = []
            elif href.lower().startswith("mailto:"):
                addr = href[7:].split("?")[0].strip()
                self._in_anchor = True
                self._anchor_kind = "mail"
                self._anchor_target = addr
                self._anchor_text = []
        fmt = self._FORMAT_TAG_MAP.get(tag)
        if fmt and not self._in_anchor:
            depth = self._format_depth[fmt]
            self._format_depth[fmt] = depth + 1
            if depth == 0:
                self._current.append(f"\x00{fmt}1\x00")

    def handle_endtag(self, tag: str) -> None:
        if self._pre_tags and self._pre_tags[-1] == tag:
            self._emit_literal_line()
            self._pre_tags.pop()
            self._flush(paragraph=True)
        elif tag in self._PARA_TAGS:
            self._flush(paragraph=True)
        elif tag in self._END_ONLY_TAGS:
            self._flush()
        if tag in self._QUOTE_TAGS and self._quote_depth:
            self._flush(paragraph=True)
            self._quote_depth -= 1
        # _BR_TAGS: no flush on end tag
        if tag == "a" and self._in_anchor:
            anchor_text = "".join(self._anchor_text).strip()
            idx = len(self._links)
            self._links.append((self._anchor_kind, self._anchor_target))
            is_url = (
                bool(_IS_URL_RE.match(anchor_text))
                or anchor_text == self._anchor_target
            )
            if anchor_text and not is_url:
                # The anchor's own words belong *to* the link, so they go
                # inside the sentinel.  They used to sit beside it as
                # ordinary text, which left the words a reader aims at
                # inert: in the terminal only the two-cell token that
                # followed them answered a click, and a mouse that landed
                # on "Contact us" did nothing at all.
                self._current.append(f"\x00LINK:{idx}:{anchor_text}\x00")
            else:
                self._current.append(f"\x00LINK:{idx}\x00")
            self._in_anchor = False
            self._anchor_kind = ""
            self._anchor_target = ""
            self._anchor_text = []
        fmt = self._FORMAT_TAG_MAP.get(tag)
        if fmt and not self._in_anchor:
            depth = self._format_depth[fmt]
            if depth > 0:
                self._format_depth[fmt] = depth - 1
                if depth == 1:
                    self._current.append(f"\x00{fmt}0\x00")

    @staticmethod
    def _is_blank(line: str) -> bool:
        """Whether *line* carries no text of its own.

        A blank line inside a quote is not empty -- it is the markers
        and nothing else -- so emptiness cannot be tested with ``!= ""``
        any more.
        """
        return not line.strip("> \t")

    def _prefixed(self, text: str) -> str:
        return ("> " * self._quote_depth + text).rstrip()

    def _emit_literal_line(self) -> None:
        """End the current line, keeping its spacing exactly as written."""
        self._lines.append(self._prefixed("".join(self._current)))
        self._current.clear()

    def _flush(
        self, *, paragraph: bool = False, add_blank_if_empty: bool = False
    ) -> None:
        text = "".join(self._current).strip()
        if text:
            self._lines.append(self._prefixed(text))
            if paragraph:
                self._lines.append(self._prefixed(""))
        elif (
            (add_blank_if_empty or paragraph)
            and self._lines
            and not self._is_blank(self._lines[-1])
        ):
            # Empty boundary after non-empty content → blank separator.
            # <br/><br/> produces this via add_blank_if_empty; paragraph-tag
            # boundaries (</ul>, </div> etc.) produce it via paragraph=True.
            self._lines.append(self._prefixed(""))
        self._current.clear()

    def result(self) -> str:
        self._flush()
        # Strip any trailing blank separator lines added by paragraph flushes.
        while self._lines and self._is_blank(self._lines[-1]):
            self._lines.pop()
        return "\n".join(self._lines)

    def links(self) -> list[tuple[str, str]]:
        return list(self._links)


def build_browser_html(raw_bytes: bytes) -> str:
    """Build a self-contained HTML page from a raw RFC 5322 message.

    - Headers are rendered in a styled table at the top.
    - The HTML body part is preferred; plain text is wrapped in ``<pre>``.
    - ``cid:`` image references are replaced with base64 data URIs so the
      file is fully self-contained (no external requests needed).
    - Attachments are listed at the bottom.
    """
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)

    subject = _header(msg, "Subject")
    from_ = _header(msg, "From")
    to = _header(msg, "To")
    cc = _header(msg, "Cc")
    date = _header(msg, "Date")

    html_body: str | None = None
    plain_body: str | None = None
    cid_map: dict[str, str] = {}  # bare Content-ID → data URI
    attachments: list[AttachmentInfo] = []
    attach_index = 1

    nested_headers: list[str] = []  # HTML blocks for attached emails

    for part in msg.walk():
        content_type = part.get_content_type()

        # Detect attached emails and build a header separator.
        if content_type == "message/rfc822":
            inner = part.get_payload()
            if isinstance(inner, list) and len(inner) > 0:
                inner_msg = inner[0]
            else:
                inner_msg = inner
            if isinstance(inner_msg, EmailMessage):
                subj = _header(inner_msg, "Subject") or "(no subject)"
                frm = _header(inner_msg, "From")
                dt = _header(inner_msg, "Date")
                raw_inner = inner_msg.as_bytes()
                nested_headers.append(
                    f"<div class='nested-header'>"
                    f"<strong>Attached email:</strong> "
                    f"{_html.escape(subj)}<br>"
                    f"From: {_html.escape(frm)}"
                    + (f"<br>Date: {_html.escape(dt)}" if dt else "")
                    + "</div>"
                )
                attachments.append(
                    AttachmentInfo(
                        index=attach_index,
                        filename=f"{_safe_filename_stem(subj)}.eml",
                        content_type="message/rfc822",
                        size_bytes=len(raw_inner),
                    )
                )
                attach_index += 1
            continue

        if part.get_content_maintype() == "multipart":
            continue

        content_id = part.get("Content-ID", "").strip().strip("<>")

        payload = part.get_payload(decode=True)

        # Build CID map for inline parts (images embedded in HTML).
        if content_id and isinstance(payload, bytes):
            b64 = base64.b64encode(payload).decode("ascii")
            cid_map[content_id] = f"data:{content_type};base64,{b64}"

        # Attachments go to the list — never to the body, so the export
        # cannot render as text a part the reader is offering as a file.
        if is_attachment_part(part):
            size = len(payload) if isinstance(payload, bytes) else 0
            attachments.append(
                AttachmentInfo(
                    index=attach_index,
                    filename=attachment_display_name(part),
                    content_type=content_type,
                    size_bytes=size,
                )
            )
            attach_index += 1
            continue

        if content_type == "text/html" and html_body is None:
            if isinstance(payload, bytes):
                charset = part.get_content_charset() or "utf-8"
                html_body = payload.decode(charset, errors="replace")
        elif (
            content_type == "text/plain"
            and plain_body is None
            and isinstance(payload, bytes)
        ):
            charset = part.get_content_charset() or "utf-8"
            plain_body = payload.decode(charset, errors="replace")

    # Resolve cid: references in the HTML body.
    if html_body is not None:

        def _replace_cid(m: re.Match[str]) -> str:
            quote, cid, end = m.group(1), m.group(2), m.group(3)
            return quote + cid_map.get(cid, f"cid:{cid}") + end

        html_body = re.sub(
            r'(["\'])cid:([^"\']+)(["\'])',
            _replace_cid,
            html_body,
            flags=re.IGNORECASE,
        )
        # If the part is a full document, extract just its <body> content so
        # we can inject our own header into a single wrapper page.
        body_match = re.search(
            r"<body[^>]*>(.*)</body>", html_body, re.IGNORECASE | re.DOTALL
        )
        body_content = body_match.group(1) if body_match else html_body

        # Carry over any <style> blocks from the original <head>.
        extra_styles = "".join(m.group(0) for m in _STYLE_BLOCK_RE.finditer(html_body))
    elif plain_body is not None:
        body_content = (
            "<pre style='white-space:pre-wrap;font-family:monospace'>"
            + _html.escape(plain_body)
            + "</pre>"
        )
        extra_styles = ""
    else:
        body_content = "<p><em>(no readable content)</em></p>"
        extra_styles = ""

    # Inject nested email headers into the body.
    if nested_headers:
        body_content += "\n".join(nested_headers)

    # Header block.
    cc_row = f"<tr><td>Cc</td><td>{_html.escape(cc)}</td></tr>" if cc else ""
    # What the receiving server found about the sender, on the From row
    # because it is a statement about From.  A `<details>` needs no
    # script, which this page has none of and must keep none of -- so
    # here, unlike in the application, the summary row is the only way
    # to shut the panel again, which is why the headline sits in it.
    auth = parse_authentication(msg)
    meaning = f"<p>{_html.escape(auth.meaning())}</p>"
    # With no report there is nothing to summarise and no method list:
    # the headline already says "not checked".
    summary = f"<p>{_html.escape(auth.label())}</p>" if auth.worth_showing else ""
    detail = (
        f"<p class='sender-detail'>{_html.escape(auth.detail())}</p>"
        if auth.worth_showing
        else ""
    )
    sender_check = (
        f"<details class='sender-check sender-{auth.verdict.value}'>"
        f"<summary title='{_html.escape(auth.headline())}'>{auth.icon}"
        f"<span class='sender-headline'>{_html.escape(auth.headline())}</span>"
        f"</summary>{summary}{meaning}{detail}"
        "</details>"
    )
    header_block = f"""
<table class="headers">
  <tr><td>From</td><td>{_html.escape(from_)} {sender_check}</td></tr>
  <tr><td>To</td><td>{_html.escape(to)}</td></tr>
  {cc_row}
  <tr><td>Date</td><td>{_html.escape(date)}</td></tr>
  <tr><td>Subject</td><td><strong>{_html.escape(subject)}</strong></td></tr>
</table>
<hr class="header-sep">
"""

    # Attachment list.
    if attachments:
        items = "".join(
            f"<li>{_html.escape(a.filename)}"
            f" <span class='att-meta'>({_html.escape(a.content_type)},"
            f" {fmt_size(a.size_bytes)})</span></li>"
            for a in attachments
        )
        att_block = (
            f"<div class='attachments'><strong>Attachments:</strong>"
            f"<ul>{items}</ul></div>"
        )
    else:
        att_block = ""

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
/* The sender's own style blocks come first on purpose.  This page
   carries Pony's header table above the message, and a rule of the
   sender's that collides with one of Pony's -- `table{{}}`, `body{{}}`,
   `td{{}}` -- would otherwise win on being later.  It cannot be made
   safe by ordering alone, since a more specific selector still wins,
   so what states something about the sender is also selected
   specifically below. */
{extra_styles}
body{{font-family:sans-serif;margin:0;padding:0;color:#222}}
table.headers{{border-collapse:collapse;width:100%;background:#f5f5f5;
              font-size:.9em;padding:.6em}}
table.headers td{{padding:3px 10px;vertical-align:top}}
table.headers td:first-child{{font-weight:bold;color:#555;
                              white-space:nowrap;width:5em}}
table.headers details.sender-check{{display:inline-block;vertical-align:middle}}
table.headers details.sender-check>summary{{display:inline;cursor:pointer;
                                           list-style:none}}
table.headers details.sender-check:not([open])>summary span.sender-headline{{
  display:none}}
table.headers details.sender-check[open]>summary{{display:block;
                                                 margin-bottom:.4em;
                                                 font-weight:bold}}
table.headers details.sender-check[open]{{display:block;margin-top:.5em;
                                         padding:.6em .8em;background:#fff;
                                         border:1px solid #ccc;border-radius:4px}}
table.headers details.sender-check p{{margin:.4em 0;font-weight:normal}}
table.headers details.sender-check p.sender-detail{{color:#777;font-size:.9em}}
table.headers details.sender-passed>summary span.sender-headline{{color:#0a6b2d}}
table.headers details.sender-failed>summary span.sender-headline{{color:#a30000}}
table.headers details.sender-unaligned>summary span.sender-headline{{color:#8a5a00}}
hr.header-sep{{border:none;border-top:1px solid #ccc;margin:0}}
.body-wrap{{padding:1em}}
.attachments{{padding:.6em 1em;background:#fffbe6;
             border-top:1px solid #e0d080;font-size:.9em}}
.attachments ul{{margin:.3em 0 0 1.2em;padding:0}}
.att-meta{{color:#777}}
.nested-header{{margin:1em 0;padding:.6em 1em;background:#eef6ff;
               border:1px solid #b0d0f0;border-radius:4px;font-size:.9em}}
</style>
</head>
<body>
{header_block}
{att_block}
<div class="body-wrap">
{body_content}
</div>
</body>
</html>"""


def extract_attachment(raw_bytes: bytes, index: int) -> AttachmentPayload | None:
    """Return the bytes of the 1-based *index*-th attachment in *raw_bytes*.

    The indexing contract must match :func:`_extract_body_and_attachments`:
    ``message/rfc822`` parts count as attachments (their bytes are the
    inner message serialised via ``EmailMessage.as_bytes``), followed by
    every part whose disposition is ``attachment`` or which carries a
    filename.  Returns ``None`` when *index* is out of range.
    """
    if index < 1:
        return None
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)

    found = 0
    for part in msg.walk():
        content_type = part.get_content_type()

        if content_type == "message/rfc822":
            inner = part.get_payload()
            if isinstance(inner, list) and inner:
                inner = inner[0]
            if isinstance(inner, EmailMessage):
                found += 1
                if found == index:
                    data = inner.as_bytes()
                    subj = _header(inner, "Subject") or "(no subject)"
                    return AttachmentPayload(
                        filename=f"{_safe_filename_stem(subj)}.eml",
                        content_type="message/rfc822",
                        size_bytes=len(data),
                        data=data,
                    )
            continue

        if part.get_content_maintype() == "multipart":
            continue

        if is_attachment_part(part):
            found += 1
            if found == index:
                payload = part.get_payload(decode=True)
                if not isinstance(payload, bytes):
                    return None
                return AttachmentPayload(
                    filename=attachment_display_name(part),
                    content_type=content_type,
                    size_bytes=len(payload),
                    data=payload,
                )
    return None


def save_one_attachment(raw_bytes: bytes, index: int, dest_dir: Path) -> str | None:
    """Write attachment *index* (1-based) of *raw_bytes* into *dest_dir*.

    Returns the filename actually written — it differs from the sender's
    when that name was unsafe or already taken — or ``None`` when the
    index is out of range.  Raises ``OSError`` on write failure.
    """
    payload = extract_attachment(raw_bytes, index)
    if payload is None:
        return None
    dest = unique_destination(dest_dir, payload.filename)
    dest.write_bytes(payload.data)
    return dest.name


def save_every_attachment(raw_bytes: bytes, dest_dir: Path) -> list[str]:
    """Write every attachment of *raw_bytes* into *dest_dir*."""
    saved: list[str] = []
    for att in render_message(raw_bytes).attachments:
        name = save_one_attachment(raw_bytes, att.index, dest_dir)
        if name:
            saved.append(name)
    return saved


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n //= 1024
    return f"{n:.1f} GB"


def _strip_html(html: str) -> tuple[str, list[tuple[str, str]]]:
    stripper = _HTMLStripper()
    stripper.feed(strip_invisible_blocks(html))
    return stripper.result(), stripper.links()


def _rejoin_wrapped_urls(text: str, known_urls: frozenset[str]) -> str:
    """Rejoin bare URLs a sender hard-wrapped, where the message vouches for it.

    A client that wraps its plain part at a fixed width cuts a long URL
    wherever the column falls, leaving ``https://host/path/382`` on one
    line and ``53`` on the next.  Nothing in the text says whether the
    next line is the rest of the URL or a word of its own, so a URL is
    only rejoined when the result is exactly a link of the message's own
    HTML alternative -- *known_urls* -- which carries the URL whole.  A
    URL cut over several lines is followed for as long as the joined
    text is still the beginning of one of those links.
    """
    if not known_urls:
        return text
    out: list[str] = []
    cursor = 0
    for m in _LINE_END_URL_RE.finditer(text):
        if m.start() < cursor or m.group() in known_urls:
            continue  # inside a URL already rejoined, or whole as it is
        joined, scan = m.group(), m.end()
        while (more := _CONTINUATION_RE.match(text, scan)) is not None:
            candidate = joined + more.group(1)
            if not any(known.startswith(candidate) for known in known_urls):
                break
            joined, scan = candidate, more.end()
            if joined in known_urls:
                out.append(text[cursor : m.start()])
                out.append(joined)
                cursor = scan
                break
    out.append(text[cursor:])
    return "".join(out)


def _inject_plaintext_links(
    text: str,
    links: list[tuple[str, str]],
    known_urls: frozenset[str] = frozenset(),
) -> str:
    """Replace bare and angle-bracketed URLs in *text* with sentinels.

    Each detected URL is appended to *links* (mutated in-place) and replaced
    with ``\\x00LINK:{idx}\\x00`` so the view layer can render a clickable token.

    Only the runs *between* sentinels are scanned.  A sentinel left by
    the HTML stripper carries the anchor's own words, and those may hold
    a URL of their own -- ``<a href="https://track.test/x">Visit
    https://real.test</a>`` is the shape -- which linkified in place
    would open a second sentinel inside the first and cut the anchor's
    words in half.  Leaving it as text is also the truthful rendering:
    the message has one link there, and where it goes is the `href`, not
    the URL the sender chose to print.
    """

    def _replace(m: re.Match[str]) -> str:
        if m.group(1) is not None:  # <https://...>
            kind, target = "web", _WHITESPACE_RE.sub("", m.group(1))
        elif m.group(2) is not None:  # <mailto:...>
            kind, target = "mail", m.group(2)[7:].split("?")[0].strip()
        elif m.group(3) is not None:  # bare https://...
            kind, target = "web", m.group(3)
        else:  # bare mailto:...
            kind, target = "mail", (m.group(4) or "")[7:].split("?")[0].strip()
        idx = len(links)
        links.append((kind, target))
        return f"\x00LINK:{idx}\x00"

    pieces: list[str] = []
    cursor = 0
    for sentinel in _SENTINEL_RE.finditer(text):
        run = _rejoin_wrapped_urls(text[cursor : sentinel.start()], known_urls)
        pieces.append(_PLAIN_LINK_RE.sub(_replace, run))
        pieces.append(sentinel.group())
        cursor = sentinel.end()
    run = _rejoin_wrapped_urls(text[cursor:], known_urls)
    pieces.append(_PLAIN_LINK_RE.sub(_replace, run))
    return "".join(pieces)
