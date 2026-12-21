"""Reading HTTP response bodies with a size and time limit.

``requests`` reads the whole body into memory on ``resp.content`` /
``resp.json()``; an endless or huge response would exhaust memory. Requests
are therefore sent with ``stream=True`` and the body is read here in chunks,
up to a limit.

Redirects are never followed and their bodies never read (:func:`send`):
``requests`` reads the body of every redirect response whole — after
decompression, past any limit — and on HTTP 307/308 it sends a POST body
(password, OTP code, refresh token) again to wherever ``Location`` points.
"""

from __future__ import annotations

import codecs
import json
import threading
import time
from typing import Any

import requests
import urllib3

from ._text import clean_text
from .exceptions import PolonConnectionError, PolonHTTPError, PolonResponseTooLarge

CHUNK_SIZE = 64 * 1024

#: Deepest nesting of lists and objects accepted in a JSON response. POL-on
#: responses nest a dozen levels at most (an organisational unit tree:
#: object → ``childUnits`` list → object…); much deeper JSON would only make
#: recursive code (``json``, :func:`~polon2_client.strip_identity_data`, the
#: caller's own) hit Python's recursion limit.
MAX_JSON_DEPTH = 100

#: Maximum length (characters) of a ``Location`` quoted in an error message.
_LOCATION_LIMIT = 300


def _content_length(resp) -> int | None:
    value = (getattr(resp, "headers", None) or {}).get("Content-Length")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None  # malformed header: rely on counting the bytes read


def _chunks(resp):
    """The body in chunks, each returned as soon as some data has arrived.

    ``iter_content()`` waits until a whole chunk (64 KiB) has come, so a
    server sending a byte now and then would keep it waiting for days without
    ever tripping the read timeout; ``read1()`` of urllib3 2 returns what is
    already there. Responses without it (test doubles, other transport
    adapters) fall back to ``iter_content()``.
    """
    read1 = getattr(getattr(resp, "raw", None), "read1", None)
    if read1 is None:
        yield from resp.iter_content(chunk_size=CHUNK_SIZE)
        return
    while chunk := read1(CHUNK_SIZE, decode_content=True):
        yield chunk


class _Watchdog:
    """Shuts the socket of a response for reading once ``seconds`` have
    passed, which wakes up a ``recv`` blocked in another thread.

    Checking the clock between chunks is not enough: a single ``read1()`` can
    block for ever inside urllib3 or ``http.client`` — gzip data that
    decompresses to nothing (empty deflate blocks), or a chunk-size line
    trickled in a byte at a time — while every single ``recv`` stays within
    the read timeout.
    """

    def __init__(self, resp, seconds: float):
        self.expired = threading.Event()
        self._shutdown = getattr(getattr(resp, "raw", None), "shutdown", None)
        self._timer = threading.Timer(seconds, self._fire)
        self._timer.daemon = True
        self._timer.start()

    def _fire(self):
        self.expired.set()
        if self._shutdown is None:
            return  # test doubles: the check between chunks has to do
        try:
            self._shutdown()
        except (ValueError, RuntimeError, OSError):
            pass  # connection already closed or released: nothing to wake up

    def cancel(self):
        self._timer.cancel()


def read_body(resp, url: str, limit: int, max_seconds: float | None = None) -> bytes:
    """Read the body of a streamed response, at most ``limit`` bytes and, if
    ``max_seconds`` is given, for at most that many seconds.

    The response is always closed (the connection goes back to the pool or,
    when reading was aborted, is dropped).

    :raises PolonResponseTooLarge: ``Content-Length`` or the bytes actually
        read (after decompression) exceed ``limit``,
    :raises PolonConnectionError: network error or timeout while reading, or
        reading took longer than ``max_seconds``.
    """
    deadline = None if max_seconds is None else time.monotonic() + max_seconds
    watchdog = None if max_seconds is None else _Watchdog(resp, max_seconds)

    def too_slow():
        return PolonConnectionError(
            f"Reading the response from {url} took longer than "
            f"{max_seconds:g} s; aborted."
        )

    try:
        length = _content_length(resp)
        if length is not None and length > limit:
            raise PolonResponseTooLarge(url, limit, length)
        chunks = []
        total = 0
        try:
            for chunk in _chunks(resp):
                total += len(chunk)
                if total > limit:
                    raise PolonResponseTooLarge(url, limit)
                chunks.append(chunk)
                if deadline is not None and time.monotonic() > deadline:
                    raise too_slow()
        except (requests.RequestException, urllib3.exceptions.HTTPError, OSError) as e:
            if watchdog is not None and watchdog.expired.is_set():
                raise too_slow() from e
            raise PolonConnectionError(
                f"Connection error while reading the response from {url}: {e}"
            ) from e
        if watchdog is not None and watchdog.expired.is_set():
            # The shut socket may look like a normal end of the body.
            raise too_slow()
        return b"".join(chunks)
    finally:
        if watchdog is not None:
            watchdog.cancel()
        resp.close()


class _RedirectRefused(Exception):
    """Raised from a response hook, before ``requests`` reads the body."""

    def __init__(self, resp):
        super().__init__(resp.status_code)
        self.resp = resp


def _refuse_redirects(resp, *args, **kwargs):
    if 300 <= resp.status_code < 400:
        raise _RedirectRefused(resp)
    return resp


def send(method, url: str, **kwargs):
    """``method(url, **kwargs)`` — ``session.get`` or ``session.post`` — as a
    streamed request that does not follow redirects.

    ``allow_redirects=False`` alone is not enough: ``requests`` still reads
    the whole body of a redirect response (to prepare ``Response.next``), so
    a response hook stops it first. Response hooks of the session run after
    it (``requests`` would otherwise replace them with the request's own).
    Hooks added by ``session.auth`` (e.g. digest auth, which reads the body)
    run before it — do not set ``auth`` on a session given to this package.

    :raises PolonHTTPError: the server answered with a redirect (HTTP 3xx),
    :raises requests.RequestException: network errors (left to the caller).
    """
    session_hooks = getattr(getattr(method, "__self__", None), "hooks", None) or {}
    own = session_hooks.get("response") or []
    # requests accepts a single callable as well as a list.
    hooks = [_refuse_redirects, *([own] if callable(own) else own)]
    try:
        resp = method(
            url,
            stream=True,
            allow_redirects=False,
            hooks={"response": hooks},
            **kwargs,
        )
    except _RedirectRefused as e:
        resp = e.resp
    reject_redirect(resp, url)
    return resp


def reject_redirect(resp, url: str) -> None:
    """Raise :class:`PolonHTTPError` (and close the response unread) if the
    response is a redirect (HTTP 3xx); redirects are never followed."""
    if not 300 <= resp.status_code < 400:
        return
    location = (getattr(resp, "headers", None) or {}).get("Location")
    resp.close()
    raise PolonHTTPError(
        resp.status_code,
        url,
        f"Redirect to {clean_text(location, _LOCATION_LIMIT) or '(no Location)'} "
        "not followed.",
    )


def body_text(body: bytes, resp) -> str:
    """The body decoded with the response's charset (UTF-8 if unknown)."""
    encoding = getattr(resp, "encoding", None) or "utf-8"
    try:
        codecs.lookup(encoding)
    except LookupError:
        encoding = "utf-8"  # unknown charset in Content-Type
    return body.decode(encoding, errors="replace")


def _depth_exceeds(data: Any, limit: int) -> bool:
    """``True`` if lists/objects in ``data`` nest deeper than ``limit``
    (checked without recursion)."""
    stack = [(data, 1)]
    while stack:
        value, depth = stack.pop()
        if isinstance(value, dict):
            children = value.values()
        elif isinstance(value, list):
            children = value
        else:
            continue
        if depth > limit:
            return True
        stack.extend(
            (child, depth + 1) for child in children if isinstance(child, dict | list)
        )
    return False


def body_json(body: bytes) -> Any:
    """The body decoded as JSON.

    :raises ValueError: not valid JSON (or not valid UTF-8/16/32), or nested
        deeper than :data:`MAX_JSON_DEPTH`.
    """
    try:
        data = json.loads(body)
    except RecursionError:
        # The C decoder gives up on very deep nesting with RecursionError,
        # which is not a ValueError.
        raise ValueError("JSON nested too deeply.") from None
    if _depth_exceeds(data, MAX_JSON_DEPTH):
        raise ValueError(f"JSON nested deeper than {MAX_JSON_DEPTH} levels.")
    return data
