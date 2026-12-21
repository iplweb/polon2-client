"""HTTP test double — no real data, no real tokens.

Token values are glued from pieces so that secret scanners do not take them
for real ones.
"""

import json

import requests

from polon2_client import TOKEN_URL


def tok(name):
    return "fake-" + "token-" + name


class FakeResponse:
    """A streamed ``requests.Response`` stand-in.

    The body is ``text`` (or ``data`` as JSON); ``chunks`` gives the body as
    an iterable of byte chunks instead (e.g. an endless generator).
    ``headers`` are sent as given — no ``Content-Length`` unless asked for.
    """

    def __init__(
        self, status_code=200, data=None, text=None, *, chunks=None, headers=None
    ):
        self.status_code = status_code
        self.headers = dict(headers or {})
        self.encoding = "utf-8"
        self.closed = False
        self.bytes_read = 0
        if chunks is not None:
            self._chunks = chunks
        else:
            if text is None:
                text = json.dumps(data) if data is not None else ""
            self._chunks = [text.encode("utf-8")]

    def iter_content(self, chunk_size=1):
        for chunk in self._chunks:
            self.bytes_read += len(chunk)
            yield chunk

    def close(self):
        self.closed = True


class FakeSession:
    """A queue of responses; records every call."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def _next(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        if not self.responses:
            raise AssertionError(f"Unexpected request {method} {url}")
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp

    def post(self, url, **kw):
        return self._next("POST", url, **kw)

    def get(self, url, **kw):
        return self._next("GET", url, **kw)

    @property
    def api_calls(self):
        return [c for c in self.calls if c["url"] != TOKEN_URL]

    @property
    def token_calls(self):
        return [c for c in self.calls if c["url"] == TOKEN_URL]


def token_response(name="1", refresh_expires_in=2592000):
    return FakeResponse(
        200,
        {
            "access_token": tok("access-" + name),
            "expires_in": 900,
            "refresh_token": tok("refresh-" + name),
            "refresh_expires_in": refresh_expires_in,
            "token_type": "Bearer",
        },
    )


def network_error():
    return requests.ConnectionError("connection refused")
