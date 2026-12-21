"""Authentication against MCL OPI (Keycloak), the login server of POL-on 2.

POL-on 2 uses the public OAuth2 client ``polon2``. Accounts with OTP enabled
can only use ``grant_type=password`` together with a ``totp`` field (the
6-digit code from an authenticator app). With ``scope=openid
offline_access`` the server returns an access token valid for 15 minutes
and an *offline* refresh token valid for 30 days since its last use.

Store only the refresh token; never store the password or the OTP code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import requests

from ._http import body_json, body_text, read_body, send
from ._text import clean_text
from .exceptions import (
    PolonConnectionError,
    PolonFormatError,
    PolonHTTPError,
    PolonLoginError,
    PolonReloginRequired,
)

#: OAuth2 client id of POL-on 2 in MCL OPI.
CLIENT_ID = "polon2"
#: Scopes requested at login; ``offline_access`` gives a 30-day refresh token.
SCOPE = "openid offline_access"
#: Keycloak token endpoint of MCL OPI.
TOKEN_URL = "https://mcl.opi.org.pl/auth/realms/OPI/protocol/openid-connect/token"

#: (connect timeout, read timeout) in seconds.
DEFAULT_TIMEOUT = (10, 120)

#: Maximum size (bytes) of a response from the token endpoint. A token
#: response is a few kilobytes (three JWTs); anything much larger is not a
#: token response.
MAX_TOKEN_RESPONSE_BYTES = 64 * 1024

#: Longest time (seconds) spent reading the body of a token endpoint
#: response, however steadily the data trickles in.
MAX_TOKEN_READ_SECONDS = 30

#: Largest ``expires_in`` / ``refresh_expires_in`` accepted (10 years).
_MAX_EXPIRES_IN = 10 * 366 * 24 * 3600

#: Maximum length (characters) of server text quoted in error messages.
_SNIPPET_LIMIT = 300

PROD = "prod"
DEMO = "demo"


@dataclass(frozen=True)
class Environment:
    """A POL-on 2 installation."""

    name: str
    #: Base URL of the API (``<api_url>/<module>-api/...``).
    api_url: str
    #: OAuth2 token endpoint.
    token_url: str = TOKEN_URL


#: Known environments: production and the public demo/test installation.
ENVIRONMENTS: dict[str, Environment] = {
    PROD: Environment(PROD, "https://polon2.opi.org.pl"),
    DEMO: Environment(DEMO, "https://polon2-demo.opi.org.pl"),
}


def get_environment(environment: str | Environment) -> Environment:
    """Return the :class:`Environment` for a name (``"prod"``, ``"demo"``)."""
    if isinstance(environment, Environment):
        return environment
    try:
        return ENVIRONMENTS[environment]
    except KeyError:
        raise ValueError(
            f"Unknown POL-on environment {environment!r}; "
            f"known: {', '.join(ENVIRONMENTS)}"
        ) from None


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Token:
    """Tokens returned by MCL OPI.

    Token values are hidden from ``repr()`` so they do not end up in logs.
    All times are timezone-aware (UTC).
    """

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    #: When the access token expires (about 15 minutes after issue).
    expires_at: datetime
    #: When the refresh token expires; ``None`` if the server did not say
    #: (Keycloak sends ``refresh_expires_in = 0`` for some offline sessions).
    refresh_expires_at: datetime | None
    #: Name of the environment the token was obtained for.
    environment: str = PROD

    def is_expired(self, margin: timedelta = timedelta(0)) -> bool:
        """``True`` if the access token expires within ``margin`` from now."""
        return self.expires_at - margin <= _now()

    def to_dict(self) -> dict:
        """JSON-serialisable form (contains secrets — store it safely)."""
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at.isoformat(),
            "refresh_expires_at": (
                self.refresh_expires_at.isoformat() if self.refresh_expires_at else None
            ),
            "environment": self.environment,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Token:
        """Inverse of :meth:`to_dict`."""
        refresh_expires_at = data.get("refresh_expires_at")
        return cls(
            access_token=data["access_token"],
            refresh_token=data["refresh_token"],
            expires_at=datetime.fromisoformat(data["expires_at"]),
            refresh_expires_at=(
                datetime.fromisoformat(refresh_expires_at)
                if refresh_expires_at
                else None
            ),
            environment=data.get("environment", PROD),
        )


class _TokenResponse:
    """A token endpoint response with its body already read (bounded)."""

    def __init__(self, resp, url):
        self.status_code = resp.status_code
        self.body = read_body(
            resp, url, MAX_TOKEN_RESPONSE_BYTES, MAX_TOKEN_READ_SECONDS
        )
        self.text = body_text(self.body, resp)


def _oauth_data(resp):
    try:
        return body_json(resp.body)
    except ValueError:
        return None


def _oauth_description(resp) -> str:
    data = _oauth_data(resp)
    if data is None:
        text = resp.text
    elif isinstance(data, dict):
        text = data.get("error_description") or data.get("error") or str(data)
    else:
        text = str(data)
    return clean_text(text, _SNIPPET_LIMIT)


def _oauth_error(resp) -> str:
    data = _oauth_data(resp)
    if not isinstance(data, dict):
        return ""
    error = data.get("error", "")
    return error if isinstance(error, str) else ""


def _token_field(data: dict, key: str) -> str:
    if key not in data:
        raise PolonFormatError(f"MCL OPI token response has no {key!r} field.")
    value = data[key]
    if not isinstance(value, str) or not value:
        raise PolonFormatError(
            f"MCL OPI token response: {key!r} is not a non-empty string."
        )
    return value


def _seconds_field(data: dict, key: str) -> int:
    """A lifetime in seconds; missing or ``null`` means 0 (unknown)."""
    value = data.get(key)
    if value is None:
        return 0
    # bool is an int in Python, but ``true`` is not a number of seconds.
    if isinstance(value, bool) or not isinstance(value, int):
        raise PolonFormatError(f"MCL OPI token response: {key!r} is not an integer.")
    if not 0 <= value <= _MAX_EXPIRES_IN:
        raise PolonFormatError(f"MCL OPI token response: {key!r} is out of range.")
    return value


def _token_from_response(data, environment: Environment) -> Token:
    now = _now()
    if not isinstance(data, dict):
        raise PolonFormatError("Unexpected response from the MCL OPI token endpoint.")
    access_token = _token_field(data, "access_token")
    refresh_token = _token_field(data, "refresh_token")
    refresh_expires_in = _seconds_field(data, "refresh_expires_in")
    return Token(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=now + timedelta(seconds=_seconds_field(data, "expires_in")),
        refresh_expires_at=(
            now + timedelta(seconds=refresh_expires_in) if refresh_expires_in else None
        ),
        environment=environment.name,
    )


def _token_request(form, environment: Environment, session, timeout):
    session = session or requests.Session()
    url = environment.token_url
    try:
        resp = send(session.post, url, data=form, timeout=timeout)
    except requests.RequestException as e:
        raise PolonConnectionError(
            f"Could not connect to the MCL OPI login server: {e}"
        ) from e
    return _TokenResponse(resp, url)


def _json(resp, url):
    try:
        return body_json(resp.body)
    except ValueError as e:
        raise PolonFormatError(f"Response from {url} is not valid JSON.") from e


def login(
    username: str,
    password: str,
    totp: str,
    environment: str | Environment = PROD,
    *,
    session: requests.Session | None = None,
    timeout=DEFAULT_TIMEOUT,
) -> Token:
    """Log in with username, password and the current OTP code.

    The password and the code are sent only in this single request to MCL
    OPI and are not kept anywhere.

    :raises PolonLoginError: wrong username, password or OTP code,
    :raises PolonConnectionError: network error,
    :raises PolonHTTPError: other HTTP error from the login server,
    :raises PolonResponseTooLarge: the response is larger than
        :data:`MAX_TOKEN_RESPONSE_BYTES`.
    """
    env = get_environment(environment)
    resp = _token_request(
        {
            "grant_type": "password",
            "client_id": CLIENT_ID,
            "username": username,
            "password": password,
            "totp": totp,
            "scope": SCOPE,
        },
        env,
        session,
        timeout,
    )
    if resp.status_code in (400, 401):
        description = _oauth_description(resp)
        raise PolonLoginError(
            "MCL OPI rejected the login (check the username, password and the "
            f"current OTP code): {description}",
            description,
        )
    if resp.status_code >= 400:
        raise PolonHTTPError(resp.status_code, env.token_url, resp.text)
    return _token_from_response(_json(resp, env.token_url), env)


def refresh(
    refresh_token: str,
    environment: str | Environment = PROD,
    *,
    session: requests.Session | None = None,
    timeout=DEFAULT_TIMEOUT,
) -> Token:
    """Get a new access token using a refresh token.

    MCL OPI returns a **new** refresh token and invalidates the old one;
    using the old one again revokes the whole session (the user has to log
    in with an OTP code again). Always store the token from the returned
    :class:`Token` before anything else, and do not refresh the same token
    concurrently.

    :raises PolonReloginRequired: the refresh token is empty, expired or
        revoked — log in again.
    """
    env = get_environment(environment)
    if not refresh_token:
        raise PolonReloginRequired("No refresh token — log in to POL-on again.")
    resp = _token_request(
        {
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": refresh_token,
        },
        env,
        session,
        timeout,
    )
    if resp.status_code in (400, 401):
        if resp.status_code == 401 or _oauth_error(resp) == "invalid_grant":
            raise PolonReloginRequired(
                "The POL-on refresh token has expired or was revoked — log in "
                f"again ({_oauth_description(resp)})."
            )
        raise PolonHTTPError(resp.status_code, env.token_url, resp.text)
    if resp.status_code >= 400:
        raise PolonHTTPError(resp.status_code, env.token_url, resp.text)
    return _token_from_response(_json(resp, env.token_url), env)
