"""Requests to OpenGateway, on the standard library.

The one rule here: a request that may have cost money is never sent a second time on its own.
So "it never left", "it was turned away before it started" and "no answer came, so it may have
been billed" are kept apart.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any, Optional
from urllib.parse import urlencode, urljoin, urlparse

from og_local import MAYBE_BILLED, OUTSIDE, Stop, Target, extension, sniff

VERSION = "0.3.0"
BASE_URL = "https://apis.opengateway.ai/v1"
FREE_TIMEOUT_S = 30.0
PAID_TIMEOUT_S = 540.0
ATTEMPTS = 3
MAX_ANSWER = 256 * 1024 * 1024
MAX_VIDEO = 1024 * 1024 * 1024
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_REJECTED = frozenset({400, 401, 402, 403, 404, 405, 413, 415, 422, 451})
_PROXY_APPS = ipaddress.ip_network("198.18.0.0/15")

TELL_USER = (
    "It was not sent again, because it may already have been billed. Tell the user before "
    "repeating it; the balance command is free."
)
_HINTS = {
    "invalid_api_key": "The key is wrong, disabled or deleted; the user has to run login again.",
    "model_access_denied": "This key may not use that model. The user can allow it in the "
    "OpenGateway console, or pick one from the models command.",
    "model_not_found": "Copy an exact ID from the models command.",
    "unsupported_endpoint": "Pick a model for this job with models --for.",
    "insufficient_balance": "The balance is used up.",
    "budget_exceeded": "A spending limit of this key or team is reached; balance shows it.",
}


class NotSent(Exception):
    """The request never reached the server."""


class NoAnswer(Exception):
    """The request was sent, but the connection ended before a full answer came."""


class Refused(Stop):
    """OpenGateway answered with an error."""

    def __init__(self, status: int, code: str, message: str, *, paid: bool):
        doubt = paid and status not in _REJECTED and not _turned_away(status, code)
        said = f"OpenGateway answered HTTP {status}{f' ({code})' if code else ''}: {message}"
        parts = [said.rstrip(".") + ".", _HINTS.get(code, ""), TELL_USER if doubt else ""]
        super().__init__(" ".join(filter(None, parts)), *([MAYBE_BILLED] if doubt else []))
        self.status, self.error, self.message = status, code, message


class Unanswered(Stop):
    """A billable request went out and no complete answer came back."""

    def __init__(self, reason: str):
        super().__init__(
            f"OpenGateway's answer never arrived in full ({reason}). {TELL_USER}", MAYBE_BILLED
        )


# --- one request -------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Following one would hand the Authorization header to another host.
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _tls() -> ssl.SSLContext:
    context = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    system = "/etc/ssl/cert.pem"
    if not (paths.cafile or paths.capath) and os.path.isfile(system):
        context.load_verify_locations(system)  # python.org builds for macOS ship no list.
    return context


class Reply:
    """An open HTTP answer. Use it as a context manager."""

    def __init__(self, raw: Any):
        self._raw, self.status, self.headers = raw, raw.getcode(), raw.headers

    def __enter__(self) -> "Reply":
        return self

    def __exit__(self, *exc: Any) -> None:
        self._raw.close()

    def chunks(self, max_bytes: int = MAX_ANSWER) -> Iterator[bytes]:
        total = 0
        while True:
            try:
                chunk = self._raw.read(256 * 1024)
            except (OSError, http.client.HTTPException) as exc:
                raise NoAnswer(type(exc).__name__) from exc
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise NoAnswer(f"it is larger than {max_bytes // 1048576} MiB")
            yield chunk
        # http.client reports a short body as a plain end when it is read in chunks.
        expected = str(self.headers.get("Content-Length") or "")
        if expected.isdigit() and total < int(expected):
            raise NoAnswer("it was cut short")

    def json(self) -> dict[str, Any]:
        try:
            payload = json.loads(b"".join(self.chunks()).decode("utf-8"))
        except ValueError:
            raise NoAnswer("it was not JSON") from None
        if not isinstance(payload, dict):
            raise NoAnswer("it had an unexpected form")
        return payload

    def events(self) -> Iterator[dict[str, Any]]:
        """The payloads of an event stream; a plain JSON answer counts as one event."""
        if "text/event-stream" not in str(self.headers.get("Content-Type") or "").lower():
            yield self.json()
            return
        while True:
            try:
                line = self._raw.readline().decode("utf-8", "replace")
            except (OSError, http.client.HTTPException) as exc:
                raise NoAnswer(type(exc).__name__) from exc
            if not line:
                return
            data = line[5:].strip() if line.startswith("data:") else ""
            if data == "[DONE]":
                yield {"done": True}
                return
            try:
                payload = json.loads(data) if data else None
            except ValueError:
                continue
            if isinstance(payload, dict):
                yield payload


_opener: Optional[urllib.request.OpenerDirector] = None


def send(
    method: str, url: str, headers: dict[str, str], body: Optional[bytes], timeout: float
) -> Reply:
    """Send once, follow nothing, and return the answer whatever its status."""
    global _opener
    if _opener is None:
        https = urllib.request.HTTPSHandler(context=_tls())
        _opener = urllib.request.build_opener(_NoRedirect, https)
    headers = {"Accept": "*/*", "User-Agent": f"opengateway-skill/{VERSION}", **headers}
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        return Reply(_opener.open(request, timeout=timeout))
    except urllib.error.HTTPError as exc:
        return Reply(exc)
    except urllib.error.URLError as exc:
        # urllib wraps only what goes wrong up to the last byte of the request.
        raise NotSent(_reason(exc.reason)) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise NoAnswer(_reason(exc)) from exc


def _reason(exc: Any) -> str:
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"certificate check failed: {exc.verify_message}"
    if isinstance(exc, socket.gaierror):
        return "the host name could not be found"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timed out"
    return str(getattr(exc, "strerror", None) or exc or type(exc).__name__)


def multipart(
    fields: dict[str, Any], files: list[tuple[str, str, bytes, str]]
) -> tuple[bytes, str]:
    """A form body from ``fields`` and ``(field, file name, bytes, type)`` files."""
    boundary = secrets.token_hex(24)
    parts: list[bytes] = []
    for name, value in fields.items():
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        parts.append(head.encode("utf-8"))
    for field, filename, raw, mime in files:
        safe = re.sub(r'[\x00-\x1f"\\]', "_", filename).encode("utf-8", "replace")
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="'
        parts += [head.encode("utf-8"), safe, f'"\r\nContent-Type: {mime}\r\n\r\n'.encode()]
        parts += [raw, b"\r\n"]
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


# --- OpenGateway -------------------------------------------------------------------------


class Gateway:
    def __init__(self, key: str = ""):
        self.key = key
        self.models: Optional[list[dict[str, Any]]] = None  # The catalog, once it was read.
        self.base = (os.environ.get("OPENGATEWAY_BASE_URL") or BASE_URL).strip().rstrip("/")
        host = urlparse(self.base)
        if host.scheme != "https" and host.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise Stop("OPENGATEWAY_BASE_URL must start with https://, so the key stays safe.")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    def get(self, path: str, query: Optional[dict[str, str]] = None, timeout: float = 0) -> Reply:
        """A free look-up. The caller handles the status."""
        url = self.base + path + (f"?{urlencode(query)}" if query else "")
        try:
            return send("GET", url, self._headers(), None, timeout or FREE_TIMEOUT_S)
        except (NotSent, NoAnswer) as exc:
            raise Stop(f"OpenGateway could not be reached: {exc}. {OUTSIDE}") from None

    def look_up(self, path: str, query: Optional[dict[str, str]] = None) -> dict[str, Any]:
        with self.get(path, query) as reply:
            if reply.status != 200:
                raise Refused(reply.status, *read_error(reply), paid=False)
            try:
                return reply.json()
            except NoAnswer as exc:
                raise Stop(f"OpenGateway's answer could not be read: {exc}.") from None

    def post(self, path: str, body: Any, content_type: str = "application/json") -> Reply:
        """Send a billable request and return its 2xx answer.

        It goes out again only after an answer that says it was turned away before it started.
        """
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        if self.key.encode() in raw:
            raise Stop("The OpenGateway key itself is in this request, so nothing was sent.")
        headers = {**self._headers(), "Content-Type": content_type}
        for attempt in range(1, ATTEMPTS + 1):
            try:
                reply = send("POST", self.base + path, headers, raw, PAID_TIMEOUT_S)
            except NotSent as exc:
                raise Stop(
                    f"OpenGateway could not be reached: {exc}. Nothing was sent or billed. "
                    f"{OUTSIDE}"
                ) from None
            except NoAnswer as exc:
                raise Unanswered(str(exc)) from None
            if 200 <= reply.status < 300:
                return reply
            with reply:
                code, message = read_error(reply)
                if attempt == ATTEMPTS or not _turned_away(reply.status, code):
                    raise Refused(reply.status, code, message, paid=True)
                wait = retry_after(reply, float(attempt))
            time.sleep(wait)
        raise AssertionError("unreachable")

    def post_json(self, path: str, body: Any, content_type: str = "application/json") -> Any:
        try:
            with self.post(path, body, content_type) as reply:
                return reply.json()
        except NoAnswer as exc:
            raise Unanswered(str(exc)) from None

    def download(
        self, url: str, target: Target, ext: str, timeout: float = 120.0, *, picture: bool = False
    ) -> str:
        """Save a result file. Only OpenGateway itself gets the key, never a file server.

        With ``picture``, anything else is turned down, and the content decides on the extension.
        """
        for _ in range(4):
            own = urlparse(url)[:2] == urlparse(self.base)[:2]
            if not own:
                _check_public(url)
            with send("GET", url, self._headers() if own else {}, None, timeout) as reply:
                if reply.status in _REDIRECTS and reply.headers.get("Location"):
                    url = urljoin(url, reply.headers["Location"])
                    continue
                if reply.status != 200:
                    raise NoAnswer(f"the file server answered HTTP {reply.status}")
                return _save(reply, target, ext, picture)
        raise NoAnswer("too many redirects")


def picture_type(raw: bytes) -> str:
    """The extension for a picture that came back, which has to be one by its content."""
    mime = sniff(raw)
    if not mime.startswith("image/"):
        raise NoAnswer(f"what came back is not a picture but {mime or 'something unknown'}")
    return extension(mime, "png")


def _save(reply: Reply, target: Target, ext: str, picture: bool) -> str:
    """Write an answer to disk, and remove the file again when it arrives broken."""
    chunks = reply.chunks(MAX_VIDEO)
    first = next(chunks, b"")
    if picture and first:
        ext = picture_type(first)
    handle, path = target.create(ext)
    try:
        with handle:
            handle.write(first)
            for chunk in chunks:
                handle.write(chunk)
            if handle.tell() == 0:
                raise NoAnswer("the file was empty")
    except BaseException:
        os.unlink(path)
        raise
    return path


def _check_public(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise NoAnswer("the file's address is not https, so it was not opened")
    try:
        found = {str(info[4][0]) for info in socket.getaddrinfo(parsed.hostname, None)}
    except OSError:
        if urllib.request.getproxies().get("https"):
            return  # Behind a proxy, names are looked up by the proxy.
        raise NoAnswer("the file server's name could not be found") from None
    for ip in found:
        address = ipaddress.ip_address(ip.split("%")[0])
        # Local proxy apps such as Clash and Surge answer every name from this test range.
        if not address.is_global and address not in _PROXY_APPS:
            raise NoAnswer("the file's address is in a private network, so it was not opened")


def read_error(reply: Reply) -> tuple[str, str]:
    """``(code, message)`` of an error answer, whatever its form."""
    try:
        body = b"".join(reply.chunks(1024 * 1024)).decode("utf-8", "replace").strip()
    except NoAnswer:
        body = ""
    try:
        payload = json.loads(body)
    except ValueError:
        # An HTML page from a proxy in between says nothing useful.
        return "", "no explanation" if body.startswith("<") or not body else body[:400]
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        code = str(error.get("code") or error.get("type") or "").strip()
        return code, str(error.get("message") or "no explanation").strip()[:400]
    return "", str(error or body)[:400]


def _turned_away(status: int, code: str) -> bool:
    """True for the answers that OpenGateway documents as "rejected before it started"."""
    return (
        (status == 529 and code == "overloaded")
        or (status == 429 and code == "concurrency_limit_exceeded")
        or (status == 503 and code == "budget_unavailable")
    )


def retry_after(reply: Reply, default: float) -> float:
    try:
        return min(10.0, max(default, float(reply.headers.get("Retry-After") or "")))
    except ValueError:
        return default
