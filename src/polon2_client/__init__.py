"""Client for the POL-on 2 API (OPI).

Quick start::

    from polon2_client import PolonClient, login

    token = login("user@example.edu.pl", password, "123456")  # OTP code
    client = PolonClient(token)
    (inst,) = client.institutions()
    client = PolonClient(token, institution=inst.id)
    for employee in client.employees():
        ...

Command line: ``polon2 --help``.
"""

__version__ = "0.3.1"

from .auth import (  # noqa: E402
    CLIENT_ID,
    DEFAULT_TIMEOUT,
    DEMO,
    ENVIRONMENTS,
    MAX_TOKEN_READ_SECONDS,
    MAX_TOKEN_RESPONSE_BYTES,
    PROD,
    TOKEN_URL,
    Environment,
    Token,
    get_environment,
    login,
    refresh,
)
from .client import (  # noqa: E402
    DEFAULT_MAX_READ_SECONDS,
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_PAGE_SIZE,
    Institution,
    Page,
    PolonClient,
    parse_page,
)
from .exceptions import (  # noqa: E402
    PolonConnectionError,
    PolonError,
    PolonFormatError,
    PolonHTTPError,
    PolonLoginError,
    PolonPermissionError,
    PolonReloginRequired,
    PolonResponseTooLarge,
)
from .identity import IDENTITY_KEYS, strip_identity_data  # noqa: E402
from .resources import (  # noqa: E402
    ARTISTIC_ACHIEVEMENTS,
    EMPLOYEES,
    PATENT_TYPES,
    PATENTS,
    PROJECTS,
    RESOURCES,
    Resource,
    get_resource,
)

__all__ = [
    "ARTISTIC_ACHIEVEMENTS",
    "CLIENT_ID",
    "DEFAULT_MAX_READ_SECONDS",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DEFAULT_PAGE_SIZE",
    "DEFAULT_TIMEOUT",
    "DEMO",
    "EMPLOYEES",
    "ENVIRONMENTS",
    "IDENTITY_KEYS",
    "MAX_TOKEN_READ_SECONDS",
    "MAX_TOKEN_RESPONSE_BYTES",
    "PATENTS",
    "PATENT_TYPES",
    "PROD",
    "PROJECTS",
    "RESOURCES",
    "TOKEN_URL",
    "Environment",
    "Institution",
    "Page",
    "PolonClient",
    "PolonConnectionError",
    "PolonError",
    "PolonFormatError",
    "PolonHTTPError",
    "PolonLoginError",
    "PolonPermissionError",
    "PolonReloginRequired",
    "PolonResponseTooLarge",
    "Resource",
    "Token",
    "__version__",
    "get_environment",
    "get_resource",
    "login",
    "parse_page",
    "refresh",
    "strip_identity_data",
]
