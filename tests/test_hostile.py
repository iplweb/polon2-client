"""Hostile or broken responses: redirects, slow bodies, odd JSON structure."""

import json
from types import SimpleNamespace

import pytest

from polon2_client import (
    MAX_TOKEN_READ_SECONDS,
    PolonClient,
    PolonConnectionError,
    PolonFormatError,
    PolonHTTPError,
    PolonPermissionError,
    _http,
    login,
    parse_page,
    refresh,
)
from polon2_client._http import MAX_JSON_DEPTH, body_json
from polon2_client._text import clean_text

from .fakes import FakeResponse, FakeSession, tok, token_response

INSTITUTION = "00000000-0000-0000-0000-000000000001"


def _client(*responses, **kw):
    s = FakeSession(token_response(), *responses)
    return PolonClient(tok("refresh-0"), institution=INSTITUTION, session=s, **kw), s


def _nested(depth):
    return "[" * depth + "]" * depth


# --- redirects ---


def test_api_requests_do_not_follow_redirects():
    client, s = _client(FakeResponse(200, {"ok": 1}))
    client.get("x")
    assert s.calls[0]["allow_redirects"] is False  # token request
    assert s.api_calls[0]["allow_redirects"] is False


def test_token_requests_do_not_follow_redirects():
    s = FakeSession(token_response(), token_response())
    login("u", "h", "000000", session=s)
    refresh(tok("r"), session=s)
    assert [c["allow_redirects"] for c in s.calls] == [False, False]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_api_redirect_is_an_error_and_its_body_is_not_read(status):
    location = "https://elsewhere.example/\x1b[2J" + "a" * 5000
    resp = FakeResponse(
        status, chunks=iter([b"x" * 1024] * 1000), headers={"Location": location}
    )
    client, _ = _client(resp)
    with pytest.raises(PolonHTTPError) as e:
        client.get("x")
    assert type(e.value) is PolonHTTPError
    assert not isinstance(e.value, PolonPermissionError)
    assert e.value.status_code == status
    assert "https://elsewhere.example/" in e.value.body
    assert "\x1b" not in str(e.value)
    assert len(str(e.value)) < 1000
    assert resp.bytes_read == 0
    assert resp.closed


@pytest.mark.parametrize("status", [302, 307, 308])
def test_login_redirect_is_an_error(status):
    resp = FakeResponse(status, headers={"Location": "http://elsewhere.example/"})
    s = FakeSession(resp)
    with pytest.raises(PolonHTTPError) as e:
        login("u", "h", "000000", session=s)
    assert e.value.status_code == status
    assert len(s.calls) == 1
    assert resp.closed


def test_refresh_redirect_without_location():
    with pytest.raises(PolonHTTPError) as e:
        refresh(tok("r"), session=FakeSession(FakeResponse(307)))
    assert "(no Location)" in str(e.value)


# --- time limit while reading the body ---


class _Raw:
    """``resp.raw`` of urllib3 2: ``read1()`` returns what has arrived."""

    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.calls = []

    def read1(self, amt, decode_content=None):
        self.calls.append((amt, decode_content))
        return next(self.chunks, b"")


class _Clock:
    def __init__(self, step):
        self.now = 0.0
        self.step = step

    def __call__(self):
        self.now += self.step
        return self.now


def test_body_is_read_with_read1_when_available():
    resp = FakeResponse(200)
    resp.raw = _Raw([b'{"a": ', b"1}"])
    client, _ = _client(resp)
    assert client.get("x") == {"a": 1}
    assert resp.raw.calls[0] == (_http.CHUNK_SIZE, True)
    assert resp.closed


def test_slow_api_body_is_aborted_at_the_deadline(monkeypatch):
    monkeypatch.setattr(_http, "time", SimpleNamespace(monotonic=_Clock(1.0)))
    resp = FakeResponse(200)
    resp.raw = _Raw(iter(lambda: b" ", None))  # one byte at a time, forever
    client, _ = _client(resp, max_read_seconds=10)
    with pytest.raises(PolonConnectionError) as e:
        client.get("x")
    assert "longer than 10 s" in str(e.value)
    assert len(resp.raw.calls) < 20
    assert resp.closed


def test_slow_token_body_is_aborted_at_the_deadline(monkeypatch):
    monkeypatch.setattr(_http, "time", SimpleNamespace(monotonic=_Clock(1.0)))
    resp = FakeResponse(200)
    resp.raw = _Raw(iter(lambda: b" ", None))
    with pytest.raises(PolonConnectionError):
        login("u", "h", "000000", session=FakeSession(resp))
    assert len(resp.raw.calls) <= MAX_TOKEN_READ_SECONDS + 2


def test_max_read_seconds_must_be_positive():
    with pytest.raises(ValueError):
        PolonClient(tok("r"), max_read_seconds=0)


# --- JSON nesting ---


def test_json_at_the_depth_limit_is_accepted():
    assert body_json(_nested(MAX_JSON_DEPTH).encode()) is not None


@pytest.mark.parametrize("depth", [MAX_JSON_DEPTH + 1, 100_000])
def test_too_deep_json_is_a_format_error(depth):
    client, _ = _client(FakeResponse(200, text=_nested(depth)))
    with pytest.raises(PolonFormatError):
        client.get("x")


def test_deep_objects_are_counted_too():
    data = {}
    for _ in range(MAX_JSON_DEPTH + 5):
        data = {"a": data}
    with pytest.raises(ValueError):
        body_json(json.dumps(data).encode())


# --- listing structure ---


@pytest.mark.parametrize(
    "response",
    [
        {"content": "abc"},
        {"content": {"a": 1}},
        {"_embedded": [1]},
        {"_embedded": "x"},
        {"content": [], "totalPages": "3"},
        {"content": [], "totalPages": True},
        {"content": [], "totalPages": -1},
        {"content": [], "page": {"totalElements": 1.5}},
        {"content": [], "total": "41", "pageable": {"pageSize": 20}},
        {"content": [], "total": 41, "pageable": {"pageSize": "20"}},
    ],
)
def test_parse_page_rejects_wrong_types(response):
    with pytest.raises(PolonFormatError):
        parse_page(response)


def test_parse_page_tolerates_odd_but_harmless_values():
    assert parse_page({"content": None}) == ([], None, None)
    assert parse_page({"_embedded": None}) == ([], None, None)
    assert parse_page({"content": [1], "total": 1, "pageable": [2]}) == ([1], None, 1)
    assert parse_page({"content": [1], "total": None, "pageable": {"pageSize": 1}}) == (
        [1],
        None,
        None,
    )
    assert parse_page(
        {"content": [], "total": 10**400, "pageable": {"pageSize": 1}}
    ) == ([], 10**400, 10**400)
    assert parse_page({"content": [], "total": 41, "pageable": {"pageSize": 20}}) == (
        [],
        3,
        41,
    )
    assert parse_page({"content": [], "total": 0, "pageable": {"pageSize": 0}}) == (
        [],
        None,
        0,
    )


def test_parse_page_error_lists_keys_bounded_and_cleaned():
    response = {f"key{i:03}\x1b[2J": i for i in range(500)}
    response["k" * 100_000] = 1
    with pytest.raises(PolonFormatError) as e:
        parse_page(response)
    message = str(e.value)
    assert "\x1b" not in message
    assert len(message) < 500
    assert "key000" in message


def test_parse_page_several_embedded_lists_message_is_bounded():
    response = {"_embedded": {f"l{i}" + "x" * 1000: [] for i in range(100)}}
    with pytest.raises(PolonFormatError) as e:
        parse_page(response)
    assert len(str(e.value)) < 500


# --- token response structure ---


@pytest.mark.parametrize(
    "fields",
    [
        {"access_token": 123},
        {"access_token": ""},
        {"refresh_token": None},
        {"refresh_token": ["x"]},
        {"expires_in": "infinite"},
        {"expires_in": True},
        {"expires_in": -1},
        {"expires_in": 10**12},
        {"refresh_expires_in": 1.5},
        {"refresh_expires_in": 10**30},
    ],
)
def test_token_response_with_wrong_types_is_a_format_error(fields):
    data = {
        "access_token": tok("a"),
        "refresh_token": tok("r"),
        "expires_in": 900,
        "refresh_expires_in": 0,
        **fields,
    }
    with pytest.raises(PolonFormatError):
        login("u", "h", "000000", session=FakeSession(FakeResponse(200, data)))


def test_token_response_null_lifetimes_mean_unknown():
    data = {
        "access_token": tok("a"),
        "refresh_token": tok("r"),
        "expires_in": None,
        "refresh_expires_in": None,
    }
    token = login("u", "h", "000000", session=FakeSession(FakeResponse(200, data)))
    assert token.refresh_expires_at is None


def test_token_response_missing_field_is_named():
    data = {"access_token": tok("a")}
    with pytest.raises(PolonFormatError) as e:
        login("u", "h", "000000", session=FakeSession(FakeResponse(200, data)))
    assert "'refresh_token'" in str(e.value)


# --- clean_text on huge input ---


def test_clean_text_cuts_huge_text_early_and_marks_it():
    result = clean_text("a" + " " * 10_000_000 + "b", 300)
    assert result == "a…"


def test_clean_text_huge_text_is_bounded():
    result = clean_text("\x00x" * 5_000_000, 300)
    assert len(result) == 300
    assert result.endswith("…")
