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
    def __init__(self, status_code=200, data=None, text=None):
        self.status_code = status_code
        self._data = data
        self.text = text if text is not None else json.dumps(data)

    def json(self):
        if self._data is None:
            raise ValueError("no JSON")
        return self._data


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
