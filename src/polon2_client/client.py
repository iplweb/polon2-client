"""HTTP client for the POL-on 2 API.

Every API request carries ``Authorization: Bearer <access token>``; requests
about an institution's data also carry ``institution: <institution UUID>``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import requests

from . import __version__
from ._http import body_json, body_text, read_body, send
from ._text import clean_text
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
    PATENT_TYPES,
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

#: Default maximum size (bytes) of one API response. The largest responses
#: are listing pages: an ``employees/find`` record is a few kilobytes, so a
#: page of 1000 records (the most the ``polon2`` tool asks for) stays well
#: under 10 MiB; the default page of 100 records is well under 1 MiB.
DEFAULT_MAX_RESPONSE_BYTES = 32 * 1024 * 1024

#: Default longest time (seconds) spent reading the body of one API
#: response. The read timeout only bounds the wait for the *next* piece of
#: data; this bounds the whole body, however steadily it trickles in.
DEFAULT_MAX_READ_SECONDS = 300

#: How many key names of an unexpected response go into an error message,
#: and how long that list may be (characters).
_KEYS_IN_MESSAGE = 20
_KEYS_MESSAGE_LIMIT = 300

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
        if not isinstance(items, list):
            raise PolonFormatError("'content' in the response is not a list.")
    elif "_embedded" in response:
        embedded = response["_embedded"] or {}
        if not isinstance(embedded, dict):
            raise PolonFormatError("'_embedded' in the response is not an object.")
        lists = [v for v in embedded.values() if isinstance(v, list)]
        if len(lists) > 1:
            raise PolonFormatError(
                f"The response has several lists in _embedded: {_keys(embedded)}"
            )
        items = lists[0] if lists else []
    elif "page" in response:
        # HAL without _embedded = empty page.
        items = []
    else:
        raise PolonFormatError(
            "The response has no list of records (no 'content' nor "
            f"'_embedded'); keys: {_keys(response)}"
        )

    page = response.get("page") if isinstance(response.get("page"), dict) else {}
    total_pages = _count(page.get("totalPages", response.get("totalPages")))
    total_items = _count(page.get("totalElements", response.get("totalElements")))
    if total_pages is None and "total" in response:
        total_items = _count(response["total"])
        pageable = response.get("pageable")
        size = _count(pageable.get("pageSize")) if isinstance(pageable, dict) else None
        if size and total_items is not None:
            # Integer ceiling: ``math.ceil(a / b)`` overflows a float for
            # huge counts.
            total_pages = -(-total_items // size)
    return items, total_pages, total_items


def _count(value: Any) -> int | None:
    """A page or record count from a listing response (``None`` if absent).

    :raises PolonFormatError: not a non-negative integer.
    """
    if value is None:
        return None
    # bool is an int in Python, but ``true`` is not a count.
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PolonFormatError(
            f"Expected a non-negative integer count in the response, got "
            f"{clean_text(repr(value), 50)}."
        )
    return value


def _keys(data: dict) -> str:
    """Key names of a response for an error message, bounded and cleaned."""
    keys = sorted(str(k) for k in data)
    text = ", ".join(keys[:_KEYS_IN_MESSAGE])
    if len(keys) > _KEYS_IN_MESSAGE:
        text += f" (and {len(keys) - _KEYS_IN_MESSAGE} more)"
    return clean_text(text, _KEYS_MESSAGE_LIMIT)


def _id(value: Any) -> str:
    """A record identifier made safe for use as one URL path segment."""
    text = str(value).strip()
    if not text:
        raise ValueError("Empty record identifier.")
    return quote(text, safe="")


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
        refresh. MCL OPI **rotates refresh tokens**: every refresh returns a
        new one and invalidates the old one, and using an old refresh token
        again revokes the whole session (checked on production). Store the
        new token at once, and never refresh the same token from two
        processes or threads at the same time — serialise refreshes (e.g.
        with a lock) and re-read the stored token before refreshing,
    :param timeout: ``requests`` timeout, default ``(10, 120)`` seconds,
    :param session: a ``requests.Session`` to use (e.g. for retries or tests),
    :param max_response_bytes: largest response body (after decompression)
        the client reads, default :data:`DEFAULT_MAX_RESPONSE_BYTES`
        (32 MiB); a larger one raises
        :class:`~polon2_client.PolonResponseTooLarge`. Raise it together
        with ``page_size`` if you fetch very large pages. Token endpoint
        responses have their own, smaller limit
        (:data:`~polon2_client.auth.MAX_TOKEN_RESPONSE_BYTES`),
    :param max_read_seconds: longest time spent reading one response body,
        default :data:`DEFAULT_MAX_READ_SECONDS`; slower raises
        :class:`~polon2_client.PolonConnectionError`.

    Redirects (HTTP 3xx) are not followed: they raise
    :class:`~polon2_client.PolonHTTPError`.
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
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        max_read_seconds: float = DEFAULT_MAX_READ_SECONDS,
    ):
        if max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be positive.")
        if max_read_seconds <= 0:
            raise ValueError("max_read_seconds must be positive.")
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
        self.max_response_bytes = max_response_bytes
        self.max_read_seconds = max_read_seconds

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
        """GET ``url``; returns ``(status code, body bytes, response)``.

        The body is read with :attr:`max_response_bytes` and
        :attr:`max_read_seconds` as the limits and the response is closed.

        :raises PolonHTTPError: the server answered with a redirect (HTTP
            3xx), which is not followed.
        """
        headers = self._headers(with_institution)
        try:
            resp = send(
                self.session.get,
                url,
                params=params,
                headers=headers,
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise PolonConnectionError(f"Connection error for {url}: {e}") from e
        body = read_body(resp, url, self.max_response_bytes, self.max_read_seconds)
        return resp.status_code, body, resp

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
        :raises PolonResponseTooLarge: the response is larger than
            :attr:`max_response_bytes`,
        :raises PolonReloginRequired: the refresh token is no longer valid.
        """
        url = self.url(path)
        status, body, resp = self._send(url, params, institution)
        if status == 401:
            logger.info("POL-on: HTTP 401 for %s — refreshing the token", url)
            self.refresh()
            status, body, resp = self._send(url, params, institution)
        if status in (401, 403):
            raise PolonPermissionError(status, url, body_text(body, resp))
        if status >= 400:
            raise PolonHTTPError(status, url, body_text(body, resp))
        try:
            return body_json(body)
        except ValueError as e:
            snippet = clean_text(body_text(body, resp), 200)
            raise PolonFormatError(
                f"Response from {url} is not valid JSON: {snippet}"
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
        self,
        resource: str | Resource,
        params: dict | None = None,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Iterator[dict]:
        """All records of a resource by name (see
        :data:`~polon2_client.resources.RESOURCES`), optionally filtered with
        the endpoint's query ``params``."""
        return self.iter_items(get_resource(resource), params, page_size=page_size)

    def employees(
        self, params: dict | None = None, *, page_size: int = DEFAULT_PAGE_SIZE
    ) -> Iterator[dict]:
        """Employees of the institution
        (``employees-api/v2.0/employees/find``). **Verified on production.**

        ``params`` are the endpoint's filters, e.g. ``{"surname": "Nowak"}``,
        ``{"employmentPeriod": "EMPLOYMENT_PERIOD", "employmentFrom":
        "2022-01-01", "employmentTo": "2025-12-31"}``.

        Records contain PESEL and identity document numbers — see
        :func:`~polon2_client.strip_identity_data`.
        """
        return self.iter_items(EMPLOYEES, params, page_size=page_size)

    def projects(
        self, params: dict | None = None, *, page_size: int = DEFAULT_PAGE_SIZE
    ) -> Iterator[dict]:
        """Research projects (``projects-api/projects/v2``). Filters: e.g.
        ``projectTitle``, ``projectNumber``, ``implementationDateFrom``.
        **Verified on production.**"""
        return self.iter_items(PROJECTS, params, page_size=page_size)

    def patents(
        self, params: dict | None = None, *, page_size: int = DEFAULT_PAGE_SIZE
    ) -> Iterator[dict]:
        """Patents, utility models and plant breeders' rights
        (``patents-api/patents``). Filters: e.g. ``productTitle``,
        ``patentType``, ``publicationDateFrom``. **Verified on production.**"""
        return self.iter_items(PATENTS, params, page_size=page_size)

    def artistic_achievements(
        self, params: dict | None = None, *, page_size: int = DEFAULT_PAGE_SIZE
    ) -> Iterator[dict]:
        """Artistic achievements (``arts-api/v1.0/artisticAchievements/find``).
        Filters: e.g. ``title``, ``lastName``, ``achievementYear``.
        **Verified on production.**"""
        return self.iter_items(ARTISTIC_ACHIEVEMENTS, params, page_size=page_size)

    # --- Single records (all read-only GET requests) ---

    def current_user(self) -> Any:
        """Basic data of the logged-in account
        (``users-api/currentuser/basicdata``: ``data.username``, names,
        e-mail). **Verified on production.**"""
        return self.get("users-api/currentuser/basicdata", institution=False)

    def employee(self, employee_id: str) -> Any:
        """Employee details (``employees-api/v2.1/employee/<id>/details``):
        personal data, ORCID, degree. ``employee_id`` is the ``employeeId``
        of an :meth:`employees` record. **Verified on production.**

        Contains identity data — see :func:`~polon2_client.strip_identity_data`.
        """
        return self.get(f"employees-api/v2.1/employee/{_id(employee_id)}/details")

    def employments(self, employee_id: str, *, all_institutions: bool = False) -> Any:
        """Employments of an employee in this institution, or in all
        institutions (``employees-api/v1.1/employee/<id>/employments/
        forInstitution`` / ``forAllInstitutions``; a list). **Verified on
        production.**"""
        scope = "forAllInstitutions" if all_institutions else "forInstitution"
        return self.get(
            f"employees-api/v1.1/employee/{_id(employee_id)}/employments/{scope}"
        )

    def archive_employments(self, employee_id: str) -> Any:
        """Past employments in all institutions
        (``employees-api/v1.0/employee/<id>/archiveEmployments``:
        ``instArchiveEmployments`` + ``otherArchiveEmployments``).
        **Verified on production.**"""
        return self.get(
            f"employees-api/v1.0/employee/{_id(employee_id)}/archiveEmployments"
        )

    def degrees_and_titles(self, employee_id: str) -> Any:
        """Professional titles, academic degrees and titles from POL-on 1 and 2
        (``employees-api/v2.0/employee/<id>/allDegreesAndTitles``:
        ``myInstitutionDegreesAndTitles`` + ``otherInstitutionsDegreesAndTitles``).
        **Verified on production.**"""
        return self.get(
            f"employees-api/v2.0/employee/{_id(employee_id)}/allDegreesAndTitles"
        )

    def discipline_statements(self, employee_id: str, *, archive: bool = False) -> Any:
        """Discipline statements (disciplines and their shares of working time)
        — current or archived (``employees-api/v1.1/employee/<id>/
        actualDisciplineStatements`` / ``archiveDisciplineStatements``:
        ``myInstDisciplineStatement`` + ``otherInstDisciplineStatements``).
        **Verified on production.**"""
        kind = "archive" if archive else "actual"
        return self.get(
            f"employees-api/v1.1/employee/{_id(employee_id)}/{kind}DisciplineStatements"
        )

    def managerial_functions(self, employee_id: str, *, archive: bool = False) -> Any:
        """Managerial functions — current or archived
        (``employees-api/v3.0/employee/<id>/managerialFunction/actual`` /
        ``archive``). **Verified on production** (``actual``)."""
        kind = "archive" if archive else "actual"
        return self.get(
            f"employees-api/v3.0/employee/{_id(employee_id)}/managerialFunction/{kind}"
        )

    def project(self, project_id: str) -> Any:
        """Project details (``projects-api/projects/project/<id>``).
        **Verified on production.**"""
        return self.get(f"projects-api/projects/project/{_id(project_id)}")

    def patent(self, patent_id: str, patent_type: str | None = None) -> Any:
        """Details of a patent, utility model or plant breeder's right.

        ``patent_type`` is the record's ``patentType`` (``INVENTION_TYPE``,
        ``UTILITY_MODEL_TYPE``, ``PLANT_TYPE``); when ``None``, the three
        detail endpoints are tried in turn until one does not answer 404.
        **Verified on production** (invention).

        :raises PolonHTTPError: HTTP 404 if no endpoint knows the record.
        """
        if patent_type is not None:
            try:
                path = PATENT_TYPES[patent_type]
            except KeyError:
                raise ValueError(
                    f"Unknown patent type {patent_type!r}; known: "
                    + ", ".join(PATENT_TYPES)
                ) from None
            return self.get(f"{path}/{_id(patent_id)}")
        last = None
        for path in PATENT_TYPES.values():
            try:
                return self.get(f"{path}/{_id(patent_id)}")
            except PolonHTTPError as e:
                if e.status_code != 404 or isinstance(e, PolonPermissionError):
                    raise
                last = e
        raise last

    def patent_statements(self, patent_id: str) -> list:
        """Discipline statements of the employees and doctoral candidates who
        are creators of a patent (``patents-api/statement/<id>/employee`` and
        ``/phdStudent``, joined). Records contain ``peselOrDocumentNumber``.
        **Verified on production.**"""
        result = []
        for who in ("employee", "phdStudent"):
            data = self.get(f"patents-api/statement/{_id(patent_id)}/{who}")
            if not isinstance(data, list):
                raise PolonFormatError(
                    f"Expected a list of statements from patents-api ({who})."
                )
            result.extend(data)
        return result

    def artistic_achievement(self, achievement_id: str) -> Any:
        """Artistic achievement details
        (``arts-api/v1.1/achievement/<id>``). From the OpenAPI spec (the
        endpoint answers on production; no record was available to check
        the response)."""
        return self.get(f"arts-api/v1.1/achievement/{_id(achievement_id)}")

    def disciplines(self, classification: str | None = None) -> list:
        """Dictionary of scientific disciplines with their domains
        (``employees-api/v1.1/public/dictionary/disciplines``; optional
        ``classificationType``: ``NEW``, ``CKSST``, ``HISTORICAL``).
        **Verified on production.**"""
        params = {"classificationType": classification} if classification else None
        data = self.get(
            "employees-api/v1.1/public/dictionary/disciplines",
            params,
            institution=False,
        )
        if not isinstance(data, list):
            raise PolonFormatError("Expected a list of disciplines.")
        return data
