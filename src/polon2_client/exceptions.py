"""Exceptions raised by polon2-client.

Every exception derives from :class:`PolonError`, so ``except PolonError``
catches all errors of this package (and nothing else).
"""


class PolonError(Exception):
    """Base class for all errors of polon2-client."""


class PolonLoginError(PolonError):
    """The MCL OPI login server rejected the username, password or OTP code.

    :ivar description: the server's ``error_description`` (or ``error``),
        useful for showing the reason to the user.
    """

    def __init__(self, message, description=""):
        super().__init__(message)
        self.description = description


class PolonReloginRequired(PolonError):
    """The refresh token is missing, expired or revoked.

    The only way out is a new interactive :func:`polon2_client.login`
    (username, password and a fresh OTP code).
    """


class PolonConnectionError(PolonError):
    """Network error: timeout, connection refused, TLS failure and the like."""


class PolonHTTPError(PolonError):
    """The server answered with an HTTP error status.

    :ivar status_code: HTTP status,
    :ivar url: requested URL,
    :ivar body: response body (as text).
    """

    def __init__(self, status_code, url, body=""):
        self.status_code = status_code
        self.url = url
        self.body = body
        super().__init__(f"POL-on returned HTTP {status_code} for {url}: {body[:500]}")


class PolonPermissionError(PolonHTTPError):
    """HTTP 401/403 despite a fresh access token.

    Usually the account lacks a role for the module (e.g. no ``*_PODGLAD``
    role in the patents module) or the ``institution`` header names an
    institution where the account has no active role.
    """


class PolonFormatError(PolonError):
    """The response has an unexpected structure (e.g. no list of records)."""
