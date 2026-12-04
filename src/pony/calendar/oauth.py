"""OAuth 2.0 loopback flow + token storage + request signing.

This module bridges the calendar to Google's OAuth 2.0 endpoints. The same
endpoints work for any Google CalDAV account; the `scope` on
`OAuthCredential` is the only knob users typically change.

Pieces:

- **Loopback flow** (`run_loopback_flow`, RFC 8252 + PKCE) — opens the
  user's browser to Google's authorization page with
  `redirect_uri=http://127.0.0.1:<random-port>/`, listens on that port
  for the redirect, and exchanges the auth code for tokens. This is
  what "Desktop app" OAuth clients use (same flow as Thunderbird, gh
  CLI, vdirsyncer, etc.). Requires a local browser.
- **Token store** (`save_tokens`, `load_tokens`) — plain JSON under
  `paths.active().token_dir`, with a best-effort 0600 chmod (ignored
  on Windows). Contains the refresh token; keep it safe.
- **Bearer auth** (`BearerTokenAuth`) — checks the expiry and invokes
  the refresh grant (RFC 6749 §6) against `_TOKEN_URL` when needed.
  Call `get_header()` to get the current ``Authorization`` header value.
  A refresh writes the token store straight away, and keeps a refresh
  token the provider replaced: RFC 6749 §6 lets the token endpoint
  return a new refresh token with the access token, and the old one may
  stop working the moment it does. Dropping it looks exactly like an
  expiry an hour later -- the access token runs out, and the refresh
  that should renew it is rejected as `invalid_grant`.

Implementation note: we deliberately do not depend on `google-auth`
or `niquests`/`requests`; all HTTP is done via `urllib.request`.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import logging
import os
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from pony.atomic import write_atomically
from pony.shell import split_command

_log = logging.getLogger(__name__)

_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_LOOPBACK_TIMEOUT_SECONDS = 300

_LOOPBACK_SUCCESS_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'>"
    "<title>Pony Express</title></head><body style='font-family:sans-serif;"
    "max-width:32em;margin:4em auto;text-align:center'>"
    "<h1>Pony Express: authorization received</h1>"
    "<p>You can close this window and return to your terminal.</p>"
    "</body></html>"
)

_LOOPBACK_ERROR_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'>"
    "<title>Pony Express: error</title></head><body style='font-family:sans-serif;"
    "max-width:32em;margin:4em auto;text-align:center'>"
    "<h1>Pony Express: authorization failed</h1>"
    "<p>{message}</p>"
    "<p>You can close this window and check the terminal.</p>"
    "</body></html>"
)


class OAuthError(RuntimeError):
    pass


class InvalidGrantError(OAuthError):
    """Raised when the provider rejects the refresh token (revoked/expired)."""


@dataclass(frozen=True, kw_only=True)
class StoredTokens:
    access_token: str
    refresh_token: str
    expiry_unix: float
    scope: str


@dataclass(frozen=True, kw_only=True)
class AuthorizationRequest:
    authorization_url: str
    redirect_uri: str
    state: str
    code_verifier: str


# Default HTTP POST using stdlib urllib -----------------------------------


def _default_http_post(
    url: str, data: dict[str, str], timeout: float
) -> dict[str, object]:
    """POST form data to `url` and return parsed JSON dict."""
    encoded = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=encoded, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            payload = json.loads(body.decode())
        except (ValueError, UnicodeDecodeError):
            payload = None
        if isinstance(payload, dict) and payload.get("error") == "invalid_grant":
            raise InvalidGrantError(
                "refresh token has been revoked or expired"
            ) from exc
        raise OAuthError(f"HTTP {exc.code} {payload!r}") from exc
    except OSError as exc:
        raise OAuthError(f"network error: {exc}") from exc
    try:
        return cast(dict[str, object], json.loads(body.decode()))
    except (ValueError, UnicodeDecodeError) as exc:
        raise OAuthError("invalid JSON response") from exc


# Loopback flow (RFC 8252 + PKCE) ---------------------------------------------


def _generate_pkce_pair() -> tuple[str, str]:
    """Generate (verifier, S256-challenge) for OAuth 2.0 PKCE.

    The verifier is a 64-byte URL-safe random string; the challenge is
    the base64url-encoded SHA-256 of the verifier (no padding), per RFC
    7636 §4.2. PKCE is required for Google "Desktop app" OAuth clients.
    """
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_authorization_url(
    *,
    client_id: str,
    redirect_uri: str,
    scope: str,
    state: str,
    code_challenge: str,
    auth_url: str = _AUTH_URL,
) -> str:
    """Build the authorization-request URL the user's browser opens.

    `access_type=offline` + `prompt=consent` ensures Google returns a
    refresh token on every flow, even after the first time the user
    authorized (otherwise re-running the flow returns access_token only
    and our token store would lose the refresh_token).
    """
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    }
    return f"{auth_url}?{urllib.parse.urlencode(params)}"


def _build_authorization_request(
    *,
    client_id: str,
    scope: str,
    redirect_uri: str,
) -> AuthorizationRequest:
    verifier, challenge = _generate_pkce_pair()
    state = secrets.token_urlsafe(16)
    auth_url = build_authorization_url(
        client_id=client_id,
        redirect_uri=redirect_uri,
        scope=scope,
        state=state,
        code_challenge=challenge,
    )
    return AuthorizationRequest(
        authorization_url=auth_url,
        redirect_uri=redirect_uri,
        state=state,
        code_verifier=verifier,
    )


def exchange_code_for_tokens(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    scope: str,
    http_post: Callable[[str, dict[str, str], float], dict[str, object]] | None = None,
    now: Callable[[], float] | None = None,
) -> StoredTokens:
    """Exchange an authorization code (loopback flow) for tokens."""
    post = http_post or _default_http_post
    clock = now or time.time
    data: dict[str, str] = {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "code_verifier": code_verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    payload = post(_TOKEN_URL, data, 30.0)
    if not isinstance(payload, dict):
        raise OAuthError(f"token exchange returned non-object JSON: {payload!r}")
    expires_in = _optional_int(payload, "expires_in", default=3600)
    return StoredTokens(
        access_token=_require_str(payload, "access_token"),
        refresh_token=_require_str(payload, "refresh_token"),
        expiry_unix=clock() + expires_in,
        scope=_optional_str(payload, "scope", default=scope),
    )


def parse_callback_url(value: str) -> dict[str, str]:
    """Parse an OAuth callback URL or query string into scalar params."""
    raw = value.strip()
    if not raw:
        raise OAuthError("missing OAuth callback URL")
    parsed = urllib.parse.urlparse(raw)
    query = parsed.query if parsed.query else raw
    parsed_qs = urllib.parse.parse_qs(query, keep_blank_values=True)
    return {key: values[0] for key, values in parsed_qs.items() if values}


def complete_authorization_request(
    request: AuthorizationRequest,
    callback_params: dict[str, str],
    *,
    client_id: str,
    client_secret: str,
    scope: str,
    http_post: Callable[[str, dict[str, str], float], dict[str, object]] | None = None,
    now: Callable[[], float] | None = None,
) -> StoredTokens:
    """Validate a callback and exchange its authorization code."""
    if callback_params.get("state") != request.state:
        raise OAuthError(
            "loopback flow: state token mismatch — refusing to "
            "complete (possible CSRF attempt)"
        )
    if "error" in callback_params:
        description = callback_params.get("error_description", "")
        raise OAuthError(
            f"loopback flow rejected: {callback_params['error']}"
            + (f" ({description})" if description else "")
        )
    code = callback_params.get("code")
    if not code:
        raise OAuthError(
            f"loopback flow: missing 'code' in callback: {callback_params!r}"
        )
    return exchange_code_for_tokens(
        client_id=client_id,
        client_secret=client_secret,
        code=code,
        code_verifier=request.code_verifier,
        redirect_uri=request.redirect_uri,
        scope=scope,
        http_post=http_post,
        now=now,
    )


def run_paste_redirect_flow(
    *,
    client_id: str,
    client_secret: str,
    scope: str,
    show_authorization_url: Callable[[str, str], None],
    read_callback_url: Callable[[], str],
    http_post: Callable[[str, dict[str, str], float], dict[str, object]] | None = None,
    now: Callable[[], float] | None = None,
) -> StoredTokens:
    """OAuth flow for a browser running on a different machine.

    The authorization request still uses a loopback redirect URI, as
    required by Desktop OAuth clients, but the calendar does not depend on
    the browser reaching this process. The user opens the URL wherever
    their browser lives, copies the final redirect URL from the browser
    address bar, and pastes it back into Pony Express.
    """
    redirect_uri = _unused_loopback_redirect_uri()
    request = _build_authorization_request(
        client_id=client_id,
        scope=scope,
        redirect_uri=redirect_uri,
    )
    show_authorization_url(request.authorization_url, request.redirect_uri)
    callback_url = read_callback_url()
    return complete_authorization_request(
        request,
        parse_callback_url(callback_url),
        client_id=client_id,
        client_secret=client_secret,
        scope=scope,
        http_post=http_post,
        now=now,
    )


def _make_callback_handler(
    received: dict[str, str],
    done: threading.Event,
) -> type[http.server.BaseHTTPRequestHandler]:
    """HTTPRequestHandler class that captures the OAuth redirect query string."""

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "chronos-oauth/1"

        def do_GET(self) -> None:  # noqa: N802 — http.server callback name
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            for key, values in params.items():
                if values:
                    received[key] = values[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if "error" in received:
                body = _LOOPBACK_ERROR_HTML.format(message=received["error"])
            elif "code" in received:
                body = _LOOPBACK_SUCCESS_HTML
            else:
                body = _LOOPBACK_ERROR_HTML.format(
                    message="Missing 'code' and 'error' in callback"
                )
            self.wfile.write(body.encode("utf-8"))
            done.set()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ARG002
            pass

    return Handler


def run_loopback_flow(
    *,
    client_id: str,
    client_secret: str,
    scope: str,
    open_browser: Callable[[str], bool] | None = None,
    server_factory: Callable[
        [tuple[str, int], type[http.server.BaseHTTPRequestHandler]],
        http.server.HTTPServer,
    ]
    | None = None,
    timeout_seconds: float = _LOOPBACK_TIMEOUT_SECONDS,
    http_post: Callable[[str, dict[str, str], float], dict[str, object]] | None = None,
    now: Callable[[], float] | None = None,
) -> StoredTokens:
    """OAuth 2.0 loopback flow with PKCE for Desktop-class clients."""
    open_browser = open_browser or webbrowser.open
    make_server = server_factory or http.server.HTTPServer
    received: dict[str, str] = {}
    done = threading.Event()
    handler_cls = _make_callback_handler(received, done)
    server = make_server(("127.0.0.1", 0), handler_cls)
    thread: threading.Thread | None = None
    try:
        port = server.server_port  # OS-assigned ephemeral port
        redirect_uri = f"http://127.0.0.1:{port}/"
        request = _build_authorization_request(
            client_id=client_id,
            scope=scope,
            redirect_uri=redirect_uri,
        )
        if not open_browser(request.authorization_url):
            raise OAuthError(
                "no browser available; cannot complete the loopback "
                f"flow (listening on port {port}). Open the URL below "
                "on a machine that can reach this one — for example "
                f"via `ssh -L {port}:localhost:{port} <this-host>`.\n\n"
                f"{request.authorization_url}\n"
            )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        if not done.wait(timeout=timeout_seconds):
            raise OAuthError(
                f"loopback flow timed out after {timeout_seconds:.0f}s; "
                "no callback received from the OAuth provider"
            )
        server.shutdown()
        thread.join(timeout=5)
        thread = None
    finally:
        if thread is not None:
            server.shutdown()
            thread.join(timeout=5)
        server.server_close()

    return complete_authorization_request(
        request,
        received,
        client_id=client_id,
        client_secret=client_secret,
        scope=scope,
        http_post=http_post,
        now=now,
    )


# Token storage ---------------------------------------------------------------


def save_tokens(path: Path, tokens: StoredTokens) -> None:
    """Atomic write of tokens to `path`. Sets 0600 perms on POSIX."""
    payload = json.dumps(
        {
            "access_token": tokens.access_token,
            "refresh_token": tokens.refresh_token,
            "expiry_unix": tokens.expiry_unix,
            "scope": tokens.scope,
        },
        indent=2,
    ).encode("utf-8")
    # Owner-only from the moment it exists: these are a refresh token
    # and an access token, and the file used to be created at the
    # ambient umask and tightened after the rename.
    write_atomically(path, payload, suffix=".json", owner_only=True)


def load_tokens(path: Path) -> StoredTokens:
    if not path.exists():
        raise OAuthError(
            f"no stored tokens at {path}. "
            "Run `pony calendar sync` from an interactive terminal to authorize."
        )
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise OAuthError(f"token file {path} is not a JSON object")
    data = cast(dict[str, object], raw)
    return StoredTokens(
        access_token=_require_str(data, "access_token"),
        refresh_token=_require_str(data, "refresh_token"),
        expiry_unix=_optional_float(data, "expiry_unix", default=0.0),
        scope=_optional_str(data, "scope", default=""),
    )


# Bearer-token HTTP auth ------------------------------------------------------


_EXPIRY_SKEW_SECONDS = 60


@dataclass(frozen=True, kw_only=True)
class RefreshedAccess:
    """What the refresh grant returned.

    *refresh_token* is empty unless the provider sent a new one, which
    RFC 6749 §6 permits it to do; where it does, the one that was sent
    with the request may stop working at once, so the new one has to
    replace it in the store.
    """

    access_token: str
    expiry_unix: float
    refresh_token: str = ""


def refresh_access_token(
    *,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    http_post: Callable[[str, dict[str, str], float], dict[str, object]] | None = None,
    now: Callable[[], float] | None = None,
) -> RefreshedAccess:
    """Exchange a refresh token for a new access token."""
    post = http_post or _default_http_post
    clock = now or time.time
    data: dict[str, str] = {
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    payload = post(_TOKEN_URL, data, 30.0)
    if not isinstance(payload, dict):
        raise OAuthError(f"token refresh returned non-object JSON: {payload!r}")
    access_token = _require_str(payload, "access_token")
    expires_in = _optional_int(payload, "expires_in", default=3600)
    rotated = _optional_str(payload, "refresh_token", default="")
    return RefreshedAccess(
        access_token=access_token,
        expiry_unix=clock() + expires_in,
        refresh_token="" if rotated == refresh_token else rotated,
    )


class BearerTokenAuth:
    """Provides Bearer auth headers; refreshes expired access tokens.

    Holds the last known access/refresh tokens and the expiry. On every
    `get_header()` call, checks the expiry against `now()` (with a 60s
    skew margin) and invokes the refresh grant if needed. The caller can
    ask whether the token `rotated` and call `persist()` to write the
    new token back to disk.
    """

    def __init__(
        self,
        *,
        stored: StoredTokens,
        client_id: str,
        client_secret: str,
        scope: str,
        token_path: Path,
        http_post: Callable[[str, dict[str, str], float], dict[str, object]]
        | None = None,
        now: Callable[[], float] | None = None,
    ) -> None:
        self._token = stored.access_token
        self._refresh_token = stored.refresh_token
        self._expiry_unix = stored.expiry_unix
        self._client_id = client_id
        self._client_secret = client_secret
        self._scope = scope
        self._token_path = token_path
        self._http_post = http_post
        self._now = now or time.time
        self._initial_token = stored.access_token
        self._initial_refresh_token = stored.refresh_token

    def get_header(self) -> str:
        """Return 'Bearer <token>', refreshing if expired."""
        if self._now() >= self._expiry_unix - _EXPIRY_SKEW_SECONDS:
            try:
                refreshed = refresh_access_token(
                    client_id=self._client_id,
                    client_secret=self._client_secret,
                    refresh_token=self._refresh_token,
                    http_post=self._http_post,
                    now=self._now,
                )
            except InvalidGrantError:
                # The one failure a reader has to be able to find
                # afterwards: it is indistinguishable, from the outside,
                # from "the token expired an hour after I used it".
                _log.warning(
                    "%s: the provider rejected the refresh token "
                    "(invalid_grant) — re-authorization is needed",
                    self._token_path.name,
                )
                raise
            self._token = refreshed.access_token
            self._expiry_unix = refreshed.expiry_unix
            if refreshed.refresh_token:
                # Kept, or the next refresh is the one that fails.
                _log.info(
                    "%s: the provider rotated the refresh token", self._token_path.name
                )
                self._refresh_token = refreshed.refresh_token
            _log.info(
                "%s: access token refreshed, valid for %.0f min",
                self._token_path.name,
                (refreshed.expiry_unix - self._now()) / 60,
            )
            # Written now rather than at the end of the run: a token
            # good for an hour is worth keeping even if what came next
            # failed, and a rotated refresh token must not be lost at
            # all.  `on_commit` still calls this, which is a no-op once
            # nothing has changed since.
            self.persist()
        return f"Bearer {self._token}"

    @property
    def rotated(self) -> bool:
        """Whether either token differs from what was last written."""
        return (
            self._token != self._initial_token
            or self._refresh_token != self._initial_refresh_token
        )

    def persist(self) -> None:
        if not self.rotated:
            return
        save_tokens(
            self._token_path,
            StoredTokens(
                access_token=self._token,
                refresh_token=self._refresh_token,
                expiry_unix=self._expiry_unix,
                scope=self._scope,
            ),
        )
        self._initial_token = self._token
        self._initial_refresh_token = self._refresh_token


def build_bearer_auth(
    *,
    client_id: str,
    client_secret: str,
    scope: str,
    token_path: Path,
) -> BearerTokenAuth:
    """Load stored tokens for an account and wrap them in BearerTokenAuth."""
    stored = load_tokens(token_path)
    return BearerTokenAuth(
        stored=stored,
        client_id=client_id,
        client_secret=client_secret,
        scope=scope,
        token_path=token_path,
    )


# Helpers ---------------------------------------------------------------------


def _require_str(data: dict[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise OAuthError(f"missing/invalid {key!r} in OAuth payload: {data!r}")
    return value


def _optional_str(data: dict[str, object], key: str, *, default: str) -> str:
    value = data.get(key)
    if isinstance(value, str):
        return value
    return default


def _optional_int(data: dict[str, object], key: str, *, default: int) -> int:
    value = data.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return default


def _optional_float(data: dict[str, object], key: str, *, default: float) -> float:
    value = data.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


def _unused_loopback_redirect_uri() -> str:
    """Return a free-looking loopback redirect URI for paste flows."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}/"


# ---------------------------------------------------------------------------
# Which flow a machine can run
# ---------------------------------------------------------------------------
#
# Whether there is a browser to open a window on is a fact about the
# environment, not a decision of either front end: the CLI prints a URL
# to paste and the TUI opens a progress screen, but both ask this.  It
# lived in the calendar's CLI, which is why the terminal UI imported a
# command-line module to find out.


def oauth_flow_mode(
    env: Mapping[str, str] | None = None,
) -> Literal["auto", "browser", "remote-browser"]:
    value = (env if env is not None else os.environ).get("CHRONOS_OAUTH_FLOW", "")
    normalized = value.strip().lower().replace("_", "-")
    if normalized in {"", "auto"}:
        return "auto"
    if normalized in {"browser", "loopback", "local-browser"}:
        return "browser"
    if normalized in {"remote", "remote-browser", "paste"}:
        return "remote-browser"
    raise OAuthError(
        "invalid CHRONOS_OAUTH_FLOW; expected auto, browser, or remote-browser"
    )


_TEXT_MODE_BROWSERS = frozenset(
    {
        "browsh",
        "elinks",
        "links",
        "links2",
        "lynx",
        "w3m",
        "www-browser",
    }
)


def use_remote_browser_flow() -> bool:
    oauth_flow = oauth_flow_mode()
    return oauth_flow == "remote-browser" or (
        oauth_flow == "auto" and not has_local_graphical_browser()
    )


def has_local_graphical_browser(
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> bool:
    real_env = env if env is not None else os.environ
    real_platform = platform if platform is not None else sys.platform
    if not browser_env_allows_graphical(real_env):
        return False
    if real_platform.startswith(("darwin", "win")):
        return True
    return bool(real_env.get("DISPLAY") or real_env.get("WAYLAND_DISPLAY"))


def browser_env_allows_graphical(env: Mapping[str, str]) -> bool:
    raw = env.get("BROWSER", "")
    if not raw.strip():
        return True
    entries = [entry.strip() for entry in raw.split(os.pathsep) if entry.strip()]
    if not entries:
        return True
    for entry in entries:
        try:
            parts = split_command(entry)
        except ValueError:
            parts = entry.split()
        if not parts:
            continue
        if Path(parts[0]).name.lower() not in _TEXT_MODE_BROWSERS:
            return True
    return False


__all__ = [
    "browser_env_allows_graphical",
    "has_local_graphical_browser",
    "oauth_flow_mode",
    "use_remote_browser_flow",
    "AuthorizationRequest",
    "BearerTokenAuth",
    "InvalidGrantError",
    "OAuthError",
    "RefreshedAccess",
    "StoredTokens",
    "build_authorization_url",
    "build_bearer_auth",
    "complete_authorization_request",
    "exchange_code_for_tokens",
    "load_tokens",
    "parse_callback_url",
    "refresh_access_token",
    "run_loopback_flow",
    "run_paste_redirect_flow",
    "save_tokens",
]
