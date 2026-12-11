from datetime import UTC, datetime, timedelta

import pytest

from polon2_client import (
    CLIENT_ID,
    DEMO,
    TOKEN_URL,
    PolonConnectionError,
    PolonFormatError,
    PolonHTTPError,
    PolonLoginError,
    PolonReloginRequired,
    Token,
    get_environment,
    login,
    refresh,
)

from .fakes import FakeResponse, FakeSession, network_error, tok, token_response


def test_login_sends_totp_and_offline_access():
    s = FakeSession(token_response())
    token = login("user", "pass" + "word", "123456", session=s)

    (call,) = s.calls
    assert call["url"] == TOKEN_URL
    assert call["data"] == {
        "grant_type": "password",
        "client_id": CLIENT_ID,
        "username": "user",
        "password": "pass" + "word",
        "totp": "123456",
        "scope": "openid offline_access",
    }
    assert call["timeout"]
    assert token.refresh_token == tok("refresh-1")
    assert token.access_token == tok("access-1")
    assert token.environment == "prod"
    now = datetime.now(UTC)
    assert token.expires_at.tzinfo is not None
    assert timedelta(minutes=14) < token.expires_at - now <= timedelta(minutes=15)
    assert timedelta(days=29) < token.refresh_expires_at - now <= timedelta(days=30)


def test_login_demo_environment():
    token = login("u", "p", "000000", DEMO, session=FakeSession(token_response()))
    assert token.environment == "demo"


def test_login_wrong_credentials():
    s = FakeSession(
        FakeResponse(
            401,
            {"error": "invalid_grant", "error_description": "Invalid user credentials"},
        )
    )
    with pytest.raises(PolonLoginError, match="Invalid user credentials") as e:
        login("u", "h", "000000", session=s)
    assert e.value.description == "Invalid user credentials"


def test_login_server_error():
    s = FakeSession(FakeResponse(503, text="unavailable"))
    with pytest.raises(PolonHTTPError) as e:
        login("u", "h", "000000", session=s)
    assert e.value.status_code == 503


def test_login_network_error():
    with pytest.raises(PolonConnectionError):
        login("u", "h", "000000", session=FakeSession(network_error()))


def test_login_response_without_refresh_token():
    s = FakeSession(FakeResponse(200, {"access_token": tok("a"), "expires_in": 900}))
    with pytest.raises(PolonFormatError, match="refresh_token"):
        login("u", "h", "000000", session=s)


def test_refresh():
    s = FakeSession(token_response("2", refresh_expires_in=0))
    token = refresh(tok("refresh-1"), session=s)
    assert s.calls[0]["data"] == {
        "grant_type": "refresh_token",
        "client_id": CLIENT_ID,
        "refresh_token": tok("refresh-1"),
    }
    assert token.refresh_token == tok("refresh-2")
    # refresh_expires_in = 0 -> expiry unknown.
    assert token.refresh_expires_at is None


def test_refresh_expired():
    s = FakeSession(
        FakeResponse(
            400, {"error": "invalid_grant", "error_description": "Offline session"}
        )
    )
    with pytest.raises(PolonReloginRequired):
        refresh(tok("refresh-1"), session=s)


def test_refresh_other_400_is_http_error():
    s = FakeSession(FakeResponse(400, {"error": "invalid_request"}))
    with pytest.raises(PolonHTTPError):
        refresh(tok("refresh-1"), session=s)


def test_refresh_without_token():
    with pytest.raises(PolonReloginRequired):
        refresh("", session=FakeSession())


def test_unknown_environment():
    with pytest.raises(ValueError, match="Unknown POL-on environment"):
        get_environment("staging")


def test_token_repr_hides_secrets_and_roundtrips():
    token = login("u", "p", "000000", session=FakeSession(token_response()))
    assert tok("access-1") not in repr(token)
    assert tok("refresh-1") not in repr(token)
    assert Token.from_dict(token.to_dict()) == token
