"""HTTP client for the POL-on 2 API.

Every API request carries ``Authorization: Bearer <access token>``; requests
about an institution's data also carry ``institution: <institution UUID>``.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import requests

from . import __version__
from .auth import (
    DEFAULT_TIMEOUT,
    PROD,
    Environment,
    Token,
    get_environment,
)
from .auth import refresh as refresh_token_request
from .exceptions import (
    PolonConnectionError,
    PolonFormatError,
    PolonHTTPError,
    PolonPermissionError,
)
from .resources import (
    ARTISTIC_ACHIEVEMENTS,
    EMPLOYEES,
    PATENTS,
    PROJECTS,
    Resource,
    get_resource,
)

logger = logging.getLogger(__name__)

#: Refresh the access token this long before it expires.
REFRESH_MARGIN = timedelta(seconds=30)

#: Safety limit for paging — protects against an endless loop if the API
#: ignored the ``page`` parameter and kept returning a full page.
MAX_PAGES = 10_000

#: Default number of records per page.
DEFAULT_PAGE_SIZE = 100

ACCEPT_HEADER = "application/json, application/hal+json, application/vnd.hal+json"
USER_AGENT = f"polon2-client/{__version__}"


@dataclass(frozen=True)
class Institution:
    """An institution where the account has active roles."""

    id: str
    name: str


@dataclass
class Page:
    """One page of a listing."""

    items: list
    #: Page number, starting from 0.
    number: int
    #: Total number of pages, if the API reported it.
    total_pages: int | None
    #: Total number of records, if the API reported it.
    total_items: int | None


def parse_page(response: Any) -> tuple[list, int | None, int | None]:
    """Extract ``(records, total pages, total records)`` from a listing response.

    Supported formats (different POL-on modules return different ones):

    - Spring ``Page``/``PageModel``: ``content`` + ``page.totalPages``
      (employees-api) or ``content`` + ``totalPages``,
    - HAL ``PagedModel``: ``_embedded.<name>`` + ``page.totalPages``
      (patents-api, projects-api),
    - ``content`` + ``total`` + ``pageable.pageSize`` (arts-api),
    - a bare list (no paging).

    :raises PolonFormatError: the response matches none of these.
    """
    if isinstance(response, list):
        return response, 1, len(response)
    if not isinstance(response, dict):
        raise PolonFormatError(
            "Expected a JSON object with a list of records, got "
            f"{type(response).__name__}."
        )

    if "content" in response:
        items = response["content"] or []
    elif "_embedded" in response:
        lists = [
            v for v in (response["_embedded"] or {}).values() if isinstance(v, list)
        ]
        if len(lists) > 1:
            raise PolonFormatError(
                "The response has several lists in _embedded: "
                + ", ".join(sorted(response["_embedded"]))
            )
        items = lists[0] if lists else []
    elif "page" in response:
        # HAL without _embedded = empty page.
        items = []
    else:
        raise PolonFormatError(
            "The response has no list of records (no 'content' nor "
            f"'_embedded'); keys: {', '.join(sorted(response))}"
        )

    page = response.get("page") if isinstance(response.get("page"), dict) else {}
    total_pages = page.get("totalPages", response.get("totalPages"))
    total_items = page.get("totalElements", response.get("totalElements"))
    if total_pages is None and "total" in response:
        total_items = response["total"]
        size = (response.get("pageable") or {}).get("pageSize")
        if size:
            total_pages = math.ceil(total_items / size)
    return items, total_pages, total_items


class PolonClient:
    """Client of the POL-on 2 API for one account and (optionally) one
    institution.

    :param token: a :class:`Token` from :func:`polon2_client.login` /
        :func:`polon2_client.refresh`, or just a refresh token string
        (the access token is then obtained on the first request),
    :param institution: institution UUID sent in the ``institution``
        header. Needed for institution data; not needed for account
        queries (:meth:`institutions`, :meth:`permissions`),
    :param environment: ``"prod"`` (default) or ``"demo"``; when ``token``
        is a :class:`Token`, defaults to the token's environment,
    :param on_token_refresh: called with the new :class:`Token` after every
        refresh. MCL may issue a **new refresh token** on refresh — store it
        instead of the old one, or the next login will be required sooner,
    :param timeout: ``requests`` timeout, default ``(10, 120)`` seconds,
    :param session: a ``requests.Session`` to use (e.g. for retries or tests).
    """

    def __init__(
        self,
        token: Token | str,
        institution: str | None = None,
        *,
        environment: str | Environment | None = None,
        on_token_refresh: Callable[[Token], None] | None = None,
        timeout=DEFAULT_TIMEOUT,
        session: requests.Session | None = None,
    ):
        if isinstance(token, Token):
            self._token: Token | None = token
            self.refresh_token = token.refresh_token
            if environment is None:
                environment = token.environment
            elif get_environment(environment).name != token.environment:
                raise ValueError(
                    f"The token was issued for {token.environment!r}, "
                    f"not {get_environment(environment).name!r}."
                )
        else:
            self._token = None
            self.refresh_token = token
        self.environment = get_environment(environment or PROD)
        self.institution = str(institution) if institution else None
        self.on_token_refresh = on_token_refresh
        self.timeout = timeout
        self.session = session or requests.Session()

    def __repr__(self):
        return f"<PolonClient {self.environment.name} institution={self.institution}>"

    # --- Tokens ---

    @property
    def token(self) -> Token | None:
        """The current :class:`Token` (``None`` before the first request when
        created from a refresh token string)."""
        return self._token

    def refresh(self) -> Token:
        """Refresh the access token now and call ``on_token_refresh``."""
        token = refresh_token_request(
            self.refresh_token,
            self.environment,
            session=self.session,
            timeout=self.timeout,
        )
        self._token = token
        self.refresh_token = token.refresh_token
        if self.on_token_refresh is not None:
            self.on_token_refresh(token)
        return token

    def _access_token(self) -> str:
        if self._token is None or self._token.is_expired(REFRESH_MARGIN):
            self.refresh()
        return self._token.access_token

    # --- Low level ---

    def url(self, path: str) -> str:
        """Absolute URL for a path relative to the API base URL."""
        return f"{self.environment.api_url}/{path.lstrip('/')}"

    def _headers(self, with_institution: bool) -> dict:
        headers = {
            "Authorization": f"Bearer {self._access_token()}",
            "Accept": ACCEPT_HEADER,
            "User-Agent": USER_AGENT,
        }
        if with_institution:
            if not self.institution:
                raise ValueError(
                    "This request needs an institution — pass institution=<UUID> "
                    "to PolonClient (see PolonClient.institutions())."
                )
            headers["institution"] = self.institution
        return headers

    def _send(self, url, params, with_institution):
        headers = self._headers(with_institution)
        try:
            return self.session.get(
                url, params=params, headers=headers, timeout=self.timeout
            )
        except requests.RequestException as e:
            raise PolonConnectionError(f"Connection error for {url}: {e}") from e

    def get(
        self,
        path: str,
        params: dict | None = None,
        *,
        institution: bool = True,
    ) -> Any:
        """GET ``path`` and return the decoded JSON.

        On HTTP 401 the access token is refreshed and the request is
        repeated once.

        :param institution: send the ``institution`` header (default);
            pass ``False`` for account-level endpoints,
        :raises PolonPermissionError: HTTP 401/403 (after the retry),
        :raises PolonHTTPError: other HTTP errors,
        :raises PolonConnectionError: network errors,
        :raises PolonFormatError: the response is not JSON,
        :raises PolonReloginRequired: the refresh token is no longer valid.
        """
        url = self.url(path)
        resp = self._send(url, params, institution)
        if resp.status_code == 401:
            logger.info("POL-on: HTTP 401 for %s — refreshing the token", url)
            self.refresh()
            resp = self._send(url, params, institution)
        if resp.status_code in (401, 403):
            raise PolonPermissionError(resp.status_code, url, resp.text)
        if resp.status_code >= 400:
            raise PolonHTTPError(resp.status_code, url, resp.text)
        try:
            return resp.json()
        except ValueError as e:
            raise PolonFormatError(
                f"Response from {url} is not valid JSON: {resp.text[:200]}"
            ) from e

    def paginate(
        self,
        path: str | Resource,
        params: dict | None = None,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Iterator[Page]:
        """Yield consecutive pages (``page`` from 0, ``size``) until the last.

        ``path`` may be a path or a :class:`~polon2_client.resources.Resource`
        (its ``params`` are merged with ``params``). Page formats: see
        :func:`parse_page`.
        """
        if isinstance(path, Resource):
            params = {**path.params, **(params or {})}
            path = path.path
        number = 0
        while number < MAX_PAGES:
            query = dict(params or {})
            query.update({"page": number, "size": page_size})
            items, total_pages, total_items = parse_page(self.get(path, query))
            yield Page(items, number, total_pages, total_items)
            number += 1
            if not items:
                return
            if total_pages is not None:
                if number >= total_pages:
                    return
            elif len(items) < page_size:
                return
        raise PolonFormatError(
            f"More than {MAX_PAGES} pages for {path} — the API probably ignores "
            "the 'page' parameter."
        )

    def iter_items(
        self,
        path: str | Resource,
        params: dict | None = None,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Iterator[Any]:
        """Like :meth:`paginate`, but yields single records."""
        for page in self.paginate(path, params, page_size=page_size):
            yield from page.items

    def count(self, path: str | Resource, params: dict | None = None) -> int:
        """Number of records of a listing, asking for a one-record page.

        Falls back to counting all records if the API does not report the
        total.
        """
        first = next(iter(self.paginate(path, params, page_size=1)))
        if first.total_items is not None:
            return int(first.total_items)
        if first.total_pages is not None:
            return int(first.total_pages)
        return sum(1 for _ in self.iter_items(path, params))

    # --- Account (no institution header) ---

    def institutions(self) -> list[Institution]:
        """Institutions where the account has active roles
        (``users-api/auth/institutionsWhereUserHasActiveRoles``).
        **Verified on production.**"""
        data = self.get(
            "users-api/auth/institutionsWhereUserHasActiveRoles", institution=False
        )
        if isinstance(data, dict):
            # Production answers with a plain ``content`` list for
            # ``Accept: application/json``; HAL clients get
            # ``_embedded.institutionDataResources``. Accept both.
            if "content" in data:
                items = data["content"]
            else:
                items = (data.get("_embedded") or {}).get(
                    "institutionDataResources", []
                )
            if not isinstance(items, list):
                raise PolonFormatError("Unexpected response with the institution list.")
        elif isinstance(data, list):
            items = data
        else:
            raise PolonFormatError("Unexpected response with the institution list.")
        return [
            Institution(str(i["institutionId"]), i.get("name") or "")
            for i in items
            if isinstance(i, dict) and i.get("institutionId")
        ]

    def permissions(self) -> Any:
        """Roles and permissions of the account
        (``users-api/currentuser/permissions``, raw JSON).
        **Verified on production.**"""
        return self.get("users-api/currentuser/permissions", institution=False)

    # --- Institution data ---

    def main_institution(self) -> Any:
        """Main institution data (``employees-api/v1.0/getMainInstitution``,
        raw JSON). **Verified on production.**"""
        return self.get("employees-api/v1.0/getMainInstitution")

    def records(
        self, resource: str | Resource, *, page_size: int = DEFAULT_PAGE_SIZE
    ) -> Iterator[dict]:
        """All records of a resource by name (see
        :data:`~polon2_client.resources.RESOURCES`)."""
        return self.iter_items(get_resource(resource), page_size=page_size)

    def employees(self, *, page_size: int = DEFAULT_PAGE_SIZE) -> Iterator[dict]:
        """Employees of the institution
        (``employees-api/v2.0/employees/find``). **Verified on production.**

        Records contain PESEL and identity document numbers — see
        :func:`~polon2_client.strip_identity_data`.
        """
        return self.iter_items(EMPLOYEES, page_size=page_size)

    def projects(self, *, page_size: int = DEFAULT_PAGE_SIZE) -> Iterator[dict]:
        """Research projects (``projects-api/projects/v2``).
        From the OpenAPI spec, **not yet verified on production**."""
        return self.iter_items(PROJECTS, page_size=page_size)

    def patents(self, *, page_size: int = DEFAULT_PAGE_SIZE) -> Iterator[dict]:
        """Patents (``patents-api/patents``).
        From the OpenAPI spec, **not yet verified on production**."""
        return self.iter_items(PATENTS, page_size=page_size)

    def artistic_achievements(
        self, *, page_size: int = DEFAULT_PAGE_SIZE
    ) -> Iterator[dict]:
        """Artistic achievements (``arts-api/v1.0/artisticAchievements/find``).
        From the OpenAPI spec, **not yet verified on production**."""
        return self.iter_items(ARTISTIC_ACHIEVEMENTS, page_size=page_size)
