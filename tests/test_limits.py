"""Limits on what the client reads from the servers and quotes from them."""

import itertools

import pytest
import requests

from polon2_client import (
    DEFAULT_MAX_RESPONSE_BYTES,
    MAX_TOKEN_RESPONSE_BYTES,
    PolonClient,
    PolonConnectionError,
    PolonFormatError,
    PolonHTTPError,
    PolonLoginError,
    PolonReloginRequired,
    PolonResponseTooLarge,
    login,
    refresh,
)
from polon2_client._text import clean_text
from polon2_client.exceptions import BODY_LIMIT, DESCRIPTION_LIMIT

from .fakes import FakeResponse, FakeSession, tok, token_response

INSTITUTION = "00000000-0000-0000-0000-000000000001"


def _client(*responses, **kw):
    s = FakeSession(token_response(), *responses)
    return PolonClient(tok("refresh-0"), institution=INSTITUTION, session=s, **kw), s


def _endless(chunk=b"x" * 65536):
    return itertools.repeat(chunk)


# --- clean_text ---


def test_clean_text_strips_control_characters_and_collapses_whitespace():
    assert clean_text("a\nb\r\n\tc\x1b[31m  d\x00e\u202ef", 100) == "a b c [31m d e f"


def test_clean_text_truncates_with_ellipsis():
    result = clean_text("x" * 50, 10)
    assert result == "x" * 9 + "…"
    assert len(result) == 10


def test_clean_text_short_text_unchanged():
    assert clean_text("Invalid user credentials", 300) == "Invalid user credentials"
    assert clean_text(None, 10) == ""


# --- token endpoint ---


def test_token_request_is_streamed_and_closed():
    resp = token_response()
    s = FakeSession(resp)
    login("u", "h", "000000", session=s)
    assert s.calls[0]["stream"] is True
    assert resp.closed


def test_login_oversize_content_length_is_not_read():
    resp = FakeResponse(
        200,
        chunks=_endless(),
        headers={"Content-Length": str(MAX_TOKEN_RESPONSE_BYTES + 1)},
    )
    with pytest.raises(PolonResponseTooLarge) as e:
        login("u", "h", "000000", session=FakeSession(resp))
    assert e.value.limit == MAX_TOKEN_RESPONSE_BYTES
    assert e.value.size == MAX_TOKEN_RESPONSE_BYTES + 1
    assert isinstance(e.value, PolonFormatError)
    assert resp.bytes_read == 0
    assert resp.closed


def test_refresh_oversize_streamed_body_without_content_length():
    resp = FakeResponse(400, chunks=_endless())
    with pytest.raises(PolonResponseTooLarge) as e:
        refresh(tok("r"), session=FakeSession(resp))
    assert e.value.size is None
    assert resp.bytes_read <= MAX_TOKEN_RESPONSE_BYTES + 65536
    assert resp.closed


def test_login_long_garbage_error_description_is_cleaned():
    description = "Bad\x1b[2J\r\nlogin\x00 " + "A" * 10_000
    s = FakeSession(
        FakeResponse(401, {"error": "invalid_grant", "error_description": description})
    )
    with pytest.raises(PolonLoginError) as e:
        login("u", "h", "000000", session=s)
    d = e.value.description
    assert d.startswith("Bad [2J login A")
    assert d.endswith("…")
    assert len(d) <= DESCRIPTION_LIMIT
    assert not any(ord(ch) < 32 for ch in d)
    assert len(str(e.value)) < 500


def test_login_non_json_error_body_is_cleaned():
    s = FakeSession(FakeResponse(401, text="<html>\n" + "z" * 5000))
    with pytest.raises(PolonLoginError) as e:
        login("u", "h", "000000", session=s)
    assert len(e.value.description) <= DESCRIPTION_LIMIT
    assert "\n" not in e.value.description


def test_relogin_message_is_bounded():
    s = FakeSession(
        FakeResponse(
            400, {"error": "invalid_grant", "error_description": "\n" + "y" * 9000}
        )
    )
    with pytest.raises(PolonReloginRequired) as e:
        refresh(tok("r"), session=s)
    assert len(str(e.value)) < 500
    assert "\n" not in str(e.value)


def test_token_read_error_is_connection_error():
    def broken():
        yield b"{"
        raise requests.ConnectionError("read timed out")

    resp = FakeResponse(200, chunks=broken())
    with pytest.raises(PolonConnectionError):
        login("u", "h", "000000", session=FakeSession(resp))
    assert resp.closed


# --- API ---


def test_default_api_limit():
    c, _ = _client()
    assert c.max_response_bytes == DEFAULT_MAX_RESPONSE_BYTES == 32 * 1024 * 1024


def test_api_limit_must_be_positive():
    with pytest.raises(ValueError):
        PolonClient(tok("r"), max_response_bytes=0)


def test_api_normal_response_parses_and_is_closed():
    resp = FakeResponse(200, chunks=[b'{"content": [', b'{"a": 1}', b"]}"])
    c, s = _client(resp)
    assert c.get("x") == {"content": [{"a": 1}]}
    assert s.api_calls[0]["stream"] is True
    assert s.api_calls[0]["timeout"] == c.timeout
    assert resp.closed


def test_api_response_exactly_at_limit_is_read():
    body = b'"' + b"x" * 98 + b'"'
    c, _ = _client(FakeResponse(200, chunks=[body]), max_response_bytes=100)
    assert c.get("x") == "x" * 98


def test_api_oversize_content_length():
    resp = FakeResponse(200, chunks=_endless(), headers={"Content-Length": "1001"})
    c, _ = _client(resp, max_response_bytes=1000)
    with pytest.raises(PolonResponseTooLarge) as e:
        c.get("x")
    assert e.value.size == 1001
    assert resp.bytes_read == 0
    assert resp.closed


def test_api_oversize_streamed_body_without_content_length():
    resp = FakeResponse(200, chunks=_endless(b"[" * 100))
    c, _ = _client(resp, max_response_bytes=1000)
    with pytest.raises(PolonResponseTooLarge, match="larger than 1000 bytes"):
        c.get("x")
    assert resp.bytes_read <= 1100
    assert resp.closed


def test_api_lying_small_content_length_is_still_bounded():
    resp = FakeResponse(
        200, chunks=_endless(b"x" * 100), headers={"Content-Length": "5"}
    )
    c, _ = _client(resp, max_response_bytes=1000)
    with pytest.raises(PolonResponseTooLarge):
        c.get("x")


def test_api_malformed_content_length_is_ignored():
    resp = FakeResponse(200, data=[1], headers={"Content-Length": "lots"})
    c, _ = _client(resp)
    assert c.get("x") == [1]


def test_api_http_error_body_is_bounded_and_cleaned():
    body = "Error\r\n\x1b]0;evil\x07" + "e" * 100_000
    c, _ = _client(FakeResponse(500, text=body))
    with pytest.raises(PolonHTTPError) as e:
        c.get("x")
    assert e.value.status_code == 500
    assert e.value.body.startswith("Error ]0;evil e")
    assert len(e.value.body) <= BODY_LIMIT
    assert e.value.body.endswith("…")
    assert len(str(e.value)) < 700
    assert not any(ord(ch) < 32 for ch in str(e.value))


def test_api_non_json_snippet_is_bounded_and_cleaned():
    c, _ = _client(FakeResponse(200, text="<html>\n<body>" + "h" * 5000))
    with pytest.raises(PolonFormatError) as e:
        c.get("x")
    assert not isinstance(e.value, PolonResponseTooLarge)
    assert "\n" not in str(e.value)
    assert len(str(e.value)) < 300


def test_http_error_constructed_directly_is_bounded():
    e = PolonHTTPError(502, "https://example.invalid/", "\n".join(["b"] * 5000))
    assert len(e.body) <= BODY_LIMIT
    assert "\n" not in e.body
