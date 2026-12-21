"""Exceptions raised by polon2-client.

Every exception derives from :class:`PolonError`, so ``except PolonError``
catches all errors of this package (and nothing else).

Text that comes from server responses (``PolonLoginError.description``,
``PolonHTTPError.body``) is cleaned of control characters and cut to a
bounded length, so a hostile or broken server cannot flood logs or inject
terminal escape sequences.
"""

from ._text import clean_text

#: Maximum length (characters) of :attr:`PolonLoginError.description`.
DESCRIPTION_LIMIT = 300
#: Maximum length (characters) of :attr:`PolonHTTPError.body`.
BODY_LIMIT = 2000
#: How much of the body goes into the message of :class:`PolonHTTPError`.
MESSAGE_BODY_LIMIT = 500


class PolonError(Exception):
    """Base class for all errors of polon2-client."""


class PolonLoginError(PolonError):
    """The MCL OPI login server rejected the username, password or OTP code.

    :ivar description: the server's ``error_description`` (or ``error``),
        useful for showing the reason to the user; cleaned of control
        characters and at most :data:`DESCRIPTION_LIMIT` characters.
    """

    def __init__(self, message, description=""):
        super().__init__(message)
        self.description = clean_text(description, DESCRIPTION_LIMIT)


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
    :ivar body: response body as text, cleaned of control characters
        (newlines become spaces) and at most :data:`BODY_LIMIT` characters.
    """

    def __init__(self, status_code, url, body=""):
        self.status_code = status_code
        self.url = url
        self.body = clean_text(body, BODY_LIMIT)
        super().__init__(
            f"POL-on returned HTTP {status_code} for {url}: "
            f"{clean_text(self.body, MESSAGE_BODY_LIMIT)}"
        )


class PolonPermissionError(PolonHTTPError):
    """HTTP 401/403 despite a fresh access token.

    Usually the account lacks a role for the module (e.g. no ``*_PODGLAD``
    role in the patents module) or the ``institution`` header names an
    institution where the account has no active role.
    """


class PolonFormatError(PolonError):
    """The response has an unexpected structure (e.g. no list of records)."""


class PolonResponseTooLarge(PolonFormatError):
    """The response body is larger than the client's limit.

    Raised as soon as ``Content-Length`` or the bytes read exceed the limit;
    the rest of the body is not read and the connection is closed.

    :ivar url: requested URL,
    :ivar limit: the limit in bytes,
    :ivar size: ``Content-Length`` if the server sent a too-large one,
        otherwise ``None`` (the body was cut off while reading).
    """

    def __init__(self, url, limit, size=None):
        self.url = url
        self.limit = limit
        self.size = size
        declared = f" (Content-Length: {size})" if size is not None else ""
        super().__init__(
            f"Response from {url} is larger than {limit} bytes{declared}; not read."
        )
