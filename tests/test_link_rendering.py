"""Link extraction and sentinel injection in ``pony.mail.message_renderer``."""

from __future__ import annotations

import unittest
from email.message import EmailMessage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from textual.markup import _to_content

from pony.mail.message_renderer import _inject_plaintext_links, render_message
from pony.tui.mail.widgets.message_view import _render_body


def _plain_msg(body: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = "alice@example.com"
    msg["To"] = "bob@example.com"
    msg["Subject"] = "test"
    msg["Date"] = "Fri, 11 Apr 2026 10:00:00 +0000"
    msg.set_content(body)
    return msg.as_bytes()


def _html_msg(html: str, plain: str = "") -> bytes:
    outer = MIMEMultipart("alternative")
    outer["From"] = "alice@example.com"
    outer["To"] = "bob@example.com"
    outer["Subject"] = "test"
    outer["Date"] = "Fri, 11 Apr 2026 10:00:00 +0000"
    if plain:
        outer.attach(MIMEText(plain, "plain"))
    outer.attach(MIMEText(html, "html"))
    return outer.as_bytes()


class HTMLAnchorExtractionTest(unittest.TestCase):
    def test_human_anchor_text_preserved(self) -> None:
        html = "<p>Click <a href='https://example.com'>here</a> for info.</p>"
        r = render_message(_html_msg(html))
        self.assertEqual(r.links, (("web", "https://example.com"),))
        # styled_body carries the anchor's words inside the sentinel, so
        # a front end can make them part of the link rather than leaving
        # them beside it as text no click reaches.
        self.assertIn("\x00LINK:0:here\x00", r.styled_body)
        # body is NUL-free and contains the URL as plain text
        self.assertNotIn("\x00", r.body)
        self.assertIn("here", r.body)
        self.assertIn("https://example.com", r.body)

    def test_url_as_anchor_text_replaced(self) -> None:
        html = "<p><a href='https://example.com'>https://example.com</a></p>"
        r = render_message(_html_msg(html))
        self.assertEqual(r.links, (("web", "https://example.com"),))
        # styled_body: URL replaced by sentinel
        self.assertNotIn("https://example.com", r.styled_body)
        self.assertIn("\x00LINK:0\x00", r.styled_body)
        # body: URL expanded back as plain text
        self.assertNotIn("\x00", r.body)
        self.assertIn("https://example.com", r.body)

    def test_empty_anchor_text(self) -> None:
        html = "<p><a href='https://x.org'></a></p>"
        r = render_message(_html_msg(html))
        self.assertEqual(r.links, (("web", "https://x.org"),))
        self.assertIn("\x00LINK:0\x00", r.styled_body)
        self.assertNotIn("\x00", r.body)
        self.assertIn("https://x.org", r.body)

    def test_a_shouted_scheme_is_still_a_link(self) -> None:
        """RFC 3986 §3.1: a scheme is case-insensitive.

        Three of the four sibling spellings of this test in
        `message_renderer` fold the case; the anchor's did not, so
        `<a href="HTTP://...">` lost its link with no sign that it had.
        """
        html = "<p>See <a href='HTTP://Example.COM/x'>the notes</a>.</p>"
        r = render_message(_html_msg(html))
        self.assertEqual(r.links, (("web", "HTTP://Example.COM/x"),))
        self.assertIn("\x00LINK:0:the notes\x00", r.styled_body)

    def test_mailto_anchor_human_text(self) -> None:
        html = "<p>Mail <a href='mailto:foo@bar.com'>Foo</a>.</p>"
        r = render_message(_html_msg(html))
        self.assertEqual(r.links, (("mail", "foo@bar.com"),))
        self.assertIn("\x00LINK:0:Foo\x00", r.styled_body)
        self.assertNotIn("\x00", r.body)
        self.assertIn("Foo", r.body)
        self.assertIn("foo@bar.com", r.body)

    def test_mailto_anchor_address_as_text(self) -> None:
        html = "<p><a href='mailto:foo@bar.com'>foo@bar.com</a></p>"
        r = render_message(_html_msg(html))
        self.assertEqual(r.links, (("mail", "foo@bar.com"),))
        # styled_body: redundant anchor text replaced by sentinel
        self.assertNotIn("foo@bar.com", r.styled_body)
        self.assertIn("\x00LINK:0\x00", r.styled_body)
        # body: address expanded as plain text
        self.assertNotIn("\x00", r.body)
        self.assertIn("foo@bar.com", r.body)

    def test_a_url_printed_inside_an_anchor_stays_text(self) -> None:
        """One anchor is one link, whatever its words print.

        The anchor's words live inside the sentinel now, and the
        plain-text linkifier runs over the result; without skipping
        sentinels it opened a second one inside the first and cut the
        words in half.  Leaving it as text is also the honest reading:
        where the link goes is the `href`, not the URL the sender chose
        to show.
        """
        html = "<p><a href='https://track.test/x'>Visit https://real.test now</a></p>"
        r = render_message(_html_msg(html))
        self.assertEqual(r.links, (("web", "https://track.test/x"),))
        self.assertEqual(r.styled_body, "\x00LINK:0:Visit https://real.test now\x00")
        self.assertNotIn("\x00", r.body)

    def test_a_bare_url_beside_an_anchor_is_still_linkified(self) -> None:
        """Skipping sentinels does not stop the text around them."""
        html = (
            "<p><a href='https://track.test/x'>Visit us</a></p>"
            "<p>Plain https://other.test here</p>"
        )
        r = render_message(_html_msg(html))
        self.assertEqual(
            r.links,
            (("web", "https://track.test/x"), ("web", "https://other.test")),
        )
        self.assertIn("\x00LINK:1\x00", r.styled_body)

    def test_multiple_links(self) -> None:
        html = "<p><a href='https://a.com'>A</a> and <a href='https://b.com'>B</a></p>"
        r = render_message(_html_msg(html))
        self.assertEqual(len(r.links), 2)
        self.assertEqual(r.links[0], ("web", "https://a.com"))
        self.assertEqual(r.links[1], ("web", "https://b.com"))

    def test_non_http_anchor_ignored(self) -> None:
        html = "<p><a href='ftp://old.server/file'>download</a></p>"
        r = render_message(_html_msg(html))
        self.assertEqual(r.links, ())
        self.assertIn("download", r.body)

    def test_mailto_query_params_stripped(self) -> None:
        html = "<p><a href='mailto:foo@bar.com?subject=Hi'>Mail</a></p>"
        r = render_message(_html_msg(html))
        self.assertEqual(r.links, (("mail", "foo@bar.com"),))


class PlainTextLinkInjectionTest(unittest.TestCase):
    def test_bare_https_url(self) -> None:
        links: list[tuple[str, str]] = []
        result = _inject_plaintext_links("Visit https://example.com today.", links)
        self.assertEqual(links, [("web", "https://example.com")])
        self.assertIn("\x00LINK:0\x00", result)
        self.assertNotIn("https://example.com", result)

    def test_bare_http_url(self) -> None:
        links: list[tuple[str, str]] = []
        result = _inject_plaintext_links("See http://old.site/page for more.", links)
        self.assertEqual(links, [("web", "http://old.site/page")])
        self.assertIn("\x00LINK:0\x00", result)

    def test_angle_bracketed_https(self) -> None:
        links: list[tuple[str, str]] = []
        result = _inject_plaintext_links("Ref: <https://example.com>.", links)
        self.assertEqual(links, [("web", "https://example.com")])
        self.assertIn("\x00LINK:0\x00", result)
        self.assertNotIn("<https://example.com>", result)

    def test_angle_bracketed_mailto(self) -> None:
        links: list[tuple[str, str]] = []
        result = _inject_plaintext_links("Write to <mailto:foo@bar.com>.", links)
        self.assertEqual(links, [("mail", "foo@bar.com")])
        self.assertIn("\x00LINK:0\x00", result)

    def test_bare_mailto(self) -> None:
        links: list[tuple[str, str]] = []
        result = _inject_plaintext_links("Email mailto:foo@bar.com here.", links)
        self.assertEqual(links, [("mail", "foo@bar.com")])
        self.assertIn("\x00LINK:0\x00", result)

    def test_no_links_unchanged(self) -> None:
        links: list[tuple[str, str]] = []
        result = _inject_plaintext_links("Plain body with no links.", links)
        self.assertEqual(links, [])
        self.assertEqual(result, "Plain body with no links.")

    def test_multiple_urls(self) -> None:
        links: list[tuple[str, str]] = []
        text = "See https://a.com and https://b.com."
        result = _inject_plaintext_links(text, links)
        self.assertEqual(len(links), 2)
        self.assertIn("\x00LINK:0\x00", result)
        self.assertIn("\x00LINK:1\x00", result)

    def test_preexisting_sentinels_not_mangled(self) -> None:
        links: list[tuple[str, str]] = [("web", "https://existing.com")]
        text = "Pre: \x00LINK:0\x00 then https://new.com end."
        result = _inject_plaintext_links(text, links)
        self.assertEqual(len(links), 2)
        self.assertIn("\x00LINK:0\x00", result)
        self.assertIn("\x00LINK:1\x00", result)


class WrappedUrlTest(unittest.TestCase):
    """URLs a sender hard-wrapped across lines of its plain part."""

    URL = "https://sede.example.es/tramites/convocatorias/convocatoria/38253"

    def test_an_angle_bracketed_url_is_rejoined_on_its_own(self) -> None:
        links: list[tuple[str, str]] = []
        text = "See <https://example.com/estrategia-pa\nra-investigadores> now."
        result = _inject_plaintext_links(text, links)
        self.assertEqual(
            links, [("web", "https://example.com/estrategia-para-investigadores")]
        )
        self.assertEqual(result, "See \x00LINK:0\x00 now.")

    def test_a_bare_url_is_rejoined_when_the_html_part_has_it_whole(self) -> None:
        links: list[tuple[str, str]] = []
        text = f"Here:\n{self.URL[:-2]}\n{self.URL[-2:]}\n\nBye."
        result = _inject_plaintext_links(text, links, frozenset({self.URL}))
        self.assertEqual(links, [("web", self.URL)])
        self.assertEqual(result, "Here:\n\x00LINK:0\x00\n\nBye.")

    def test_a_url_cut_over_several_lines_is_followed(self) -> None:
        links: list[tuple[str, str]] = []
        text = f"{self.URL[:20]}\n{self.URL[20:40]}\r\n{self.URL[40:]}\nnext"
        result = _inject_plaintext_links(text, links, frozenset({self.URL}))
        self.assertEqual(links, [("web", self.URL)])
        self.assertEqual(result, "\x00LINK:0\x00\nnext")

    def test_a_bare_url_is_left_alone_without_the_html_part(self) -> None:
        links: list[tuple[str, str]] = []
        text = f"{self.URL[:-2]}\n{self.URL[-2:]}"
        _inject_plaintext_links(text, links)
        self.assertEqual(links, [("web", self.URL[:-2])])

    def test_a_next_line_that_does_not_complete_a_known_link_stays(self) -> None:
        links: list[tuple[str, str]] = []
        text = "https://example.com/a\nb\nhttps://example.com/x\ny"
        known = frozenset({"https://example.com/abc", "https://example.com/x"})
        result = _inject_plaintext_links(text, links, known)
        self.assertEqual(
            links, [("web", "https://example.com/a"), ("web", "https://example.com/x")]
        )
        self.assertEqual(result, "\x00LINK:0\x00\nb\n\x00LINK:1\x00\ny")

    def test_render_message_rejoins_against_its_own_html_part(self) -> None:
        plain = f"Apply at\n{self.URL[:-2]}\n{self.URL[-2:]}\n"
        html = f"<p>Apply at <a href='{self.URL}'>{self.URL}</a></p>"
        r = render_message(_html_msg(html, plain))
        self.assertEqual(r.links, (("web", self.URL),))
        self.assertIn(self.URL, r.body)
        self.assertNotIn(f"\n{self.URL[-2:]}\n", r.body)


class RenderMessageLinksTest(unittest.TestCase):
    def test_plain_text_message_captures_links(self) -> None:
        body = "Go to https://docs.example.com for details."
        r = render_message(_plain_msg(body))
        self.assertEqual(r.links, (("web", "https://docs.example.com"),))
        self.assertIn("\x00LINK:0\x00", r.styled_body)
        self.assertNotIn("\x00", r.body)
        self.assertIn("https://docs.example.com", r.body)

    def test_plain_text_no_links(self) -> None:
        r = render_message(_plain_msg("Just text, no links."))
        self.assertEqual(r.links, ())
        self.assertNotIn("\x00", r.body)
        self.assertNotIn("\x00", r.styled_body)

    def test_html_only_message(self) -> None:
        html = "<p><a href='https://x.com'>X</a></p>"
        r = render_message(_html_msg(html))
        self.assertIn(("web", "https://x.com"), r.links)


class RenderBodyMarkupTest(unittest.TestCase):
    """Verify that _render_body produces valid Textual markup in edge cases."""

    def _assert_valid_markup(
        self, body: str, links: tuple[tuple[str, str], ...]
    ) -> str:
        markup = _render_body(body, links)
        # _to_content raises MarkupError if the markup is unbalanced
        _to_content(markup)
        return markup

    def test_plain_text_no_links(self) -> None:
        self._assert_valid_markup("Hello world.", ())

    def test_web_link(self) -> None:
        body = "Visit \x00LINK:0\x00 for info."
        markup = self._assert_valid_markup(body, (("web", "https://x.com"),))
        self.assertIn("activate_link", markup)

    def test_mail_link(self) -> None:
        body = "Contact \x00LINK:0\x00 for help."
        markup = self._assert_valid_markup(body, (("mail", "user@example.com"),))
        self.assertIn("compose_link", markup)

    def test_the_anchors_words_are_inside_the_click_region(self) -> None:
        """What a reader aims a mouse at is what answers the click.

        The words used to be drawn before the markup that made the token
        clickable, so a click on them reached nothing at all.
        """
        body = "Please \x00LINK:0:Contact Ada\x00 today."
        markup = self._assert_valid_markup(body, (("mail", "ada@example.test"),))
        self.assertIn("compose_link('0')\"]Contact Ada ", markup)
        # And the token still marks it as a link to the eye.
        self.assertIn("\u2709", markup)

    def test_a_bracket_in_the_anchors_words_is_escaped(self) -> None:
        """Anchor text is the sender's, and it lands inside markup."""
        body = "\x00LINK:0:[URGENT] read this\x00"
        markup = self._assert_valid_markup(body, (("web", "https://x.com"),))
        self.assertIn("\\[URGENT]", markup)

    def test_bracket_before_link_sentinel(self) -> None:
        # Regression: HTML email with [<a href="mailto:...">addr</a>] produces
        # a '[' segment immediately before the link markup.  Rich 14.x does not
        # escape a bare '[' that isn't followed by a tag-like pattern, so the
        # markup parser used to see '[[@click=...]...[/]]' — the outer '[' ate
        # the [@click] tag, leaving [/] with nothing to close.
        body = "Reply to [\x00LINK:0\x00]"
        self._assert_valid_markup(body, (("mail", "user@example.com"),))

    def test_bracket_after_link_sentinel(self) -> None:
        body = "\x00LINK:0\x00] trailing bracket"
        self._assert_valid_markup(body, (("web", "https://x.com"),))

    def test_brackets_around_multiple_links(self) -> None:
        body = "See [\x00LINK:0\x00] and [\x00LINK:1\x00]."
        self._assert_valid_markup(
            body, (("web", "https://a.com"), ("mail", "b@example.com"))
        )

    def test_square_brackets_in_plain_text_rendered_as_literal(self) -> None:
        body = "Reference [1] and [SPAM] tag."
        markup = self._assert_valid_markup(body, ())
        content = str(_to_content(markup))
        self.assertIn("[1]", content)
        self.assertIn("[SPAM]", content)

    def test_bold_sentinel(self) -> None:
        body = "\x00B1\x00important\x00B0\x00"
        markup = self._assert_valid_markup(body, ())
        self.assertIn("[bold]", markup)
        self.assertIn("[/bold]", markup)
        self.assertIn("important", markup)

    def test_italic_sentinel(self) -> None:
        body = "\x00I1\x00emphasis\x00I0\x00"
        markup = self._assert_valid_markup(body, ())
        self.assertIn("[italic]", markup)
        self.assertIn("[/italic]", markup)

    def test_underline_sentinel(self) -> None:
        body = "\x00U1\x00underlined\x00U0\x00"
        markup = self._assert_valid_markup(body, ())
        self.assertIn("[underline]", markup)
        self.assertIn("[/underline]", markup)

    def test_strikethrough_sentinel(self) -> None:
        body = "\x00S1\x00deleted\x00S0\x00"
        markup = self._assert_valid_markup(body, ())
        self.assertIn("[strike]", markup)
        self.assertIn("[/strike]", markup)

    def test_bold_with_link(self) -> None:
        body = "\x00B1\x00Visit \x00LINK:0\x00 now\x00B0\x00"
        markup = self._assert_valid_markup(body, (("web", "https://x.com"),))
        self.assertIn("[bold]", markup)
        self.assertIn("activate_link", markup)
        self.assertIn("[/bold]", markup)


class HTMLFormattingTest(unittest.TestCase):
    """Verify that HTML bold/italic/underline produce sentinels in styled_body."""

    def test_bold_tag(self) -> None:
        r = render_message(_html_msg("<p>Hello <b>world</b>!</p>"))
        self.assertIn("\x00B1\x00", r.styled_body)
        self.assertIn("\x00B0\x00", r.styled_body)
        self.assertIn("world", r.styled_body)
        self.assertNotIn("\x00", r.body)
        self.assertIn("world", r.body)

    def test_strong_tag(self) -> None:
        r = render_message(_html_msg("<p><strong>Important</strong></p>"))
        self.assertIn("\x00B1\x00", r.styled_body)
        self.assertIn("\x00B0\x00", r.styled_body)

    def test_italic_tag(self) -> None:
        r = render_message(_html_msg("<p><i>slanted</i></p>"))
        self.assertIn("\x00I1\x00", r.styled_body)
        self.assertIn("\x00I0\x00", r.styled_body)

    def test_em_tag(self) -> None:
        r = render_message(_html_msg("<p><em>emphasis</em></p>"))
        self.assertIn("\x00I1\x00", r.styled_body)

    def test_underline_tag(self) -> None:
        r = render_message(_html_msg("<p><u>underlined</u></p>"))
        self.assertIn("\x00U1\x00", r.styled_body)
        self.assertIn("\x00U0\x00", r.styled_body)

    def test_strikethrough_tag(self) -> None:
        r = render_message(_html_msg("<p><s>old</s></p>"))
        self.assertIn("\x00S1\x00", r.styled_body)
        self.assertIn("\x00S0\x00", r.styled_body)

    def test_del_tag(self) -> None:
        r = render_message(_html_msg("<p><del>removed</del></p>"))
        self.assertIn("\x00S1\x00", r.styled_body)

    def test_nested_bold_italic(self) -> None:
        r = render_message(_html_msg("<p><b><i>both</i></b></p>"))
        self.assertIn("\x00B1\x00", r.styled_body)
        self.assertIn("\x00I1\x00", r.styled_body)
        self.assertIn("both", r.styled_body)

    def test_no_format_sentinels_in_plain_text_message(self) -> None:
        r = render_message(_plain_msg("Hello, **not** markdown."))
        self.assertNotIn("\x00", r.body)
        self.assertNotIn("\x00B", r.styled_body)
