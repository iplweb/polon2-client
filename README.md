# polon2-client

Python client for the **POL-on 2 API** — the Polish integrated information
system on science and higher education run by OPI PIB
(<https://polon2.opi.org.pl>).

- login to MCL OPI (Keycloak) with password **and OTP code**,
- automatic access-token refresh with a 30-day offline refresh token,
- the `institution` header, paging over the three response formats used by
  POL-on modules,
- iterators over employees, research projects, patents and artistic
  achievements,
- `strip_identity_data()` to drop PESEL and identity document numbers before
  you store anything,
- a small `polon2` command line tool,
- one dependency (`requests`), no framework, typed (`py.typed`).

> Unofficial. Not affiliated with OPI PIB.

## Installation

Not on PyPI yet. Install from GitHub:

```bash
pip install "polon2-client @ git+https://github.com/iplweb/polon2-client@v0.1.0"
# or
uv add "polon2-client @ git+https://github.com/iplweb/polon2-client@v0.1.0"
# CLI only:
uv tool install "git+https://github.com/iplweb/polon2-client@v0.1.0"
```

Python 3.11+.

## Account

You need a POL-on 2 account in MCL OPI with **OTP (two-factor) enabled** and
roles in the institution's modules (e.g. `*_PODGLAD` — read access — in
employees, projects, patents, arts). Accounts with OTP can log in only with
`grant_type=password` plus the current `totp` code, so the first login is
always interactive. After that the offline refresh token (valid for 30 days
since its last use) is enough.

## Usage

```python
from polon2_client import PolonClient, login, strip_identity_data

# 1. Interactive login: password + 6-digit code from the authenticator app.
token = login("user@example.edu.pl", password, "123456")  # environment="prod"
# token.refresh_token — store it (encrypted); never store the password/OTP.
# token.refresh_expires_at — aware UTC datetime (or None if unknown)


def save(new_token):
    # MCL may rotate the refresh token on every refresh: store the new one.
    store_somewhere(new_token.refresh_token)


# 2. Account-level queries need no institution.
client = PolonClient(token, on_token_refresh=save)
for inst in client.institutions():
    print(inst.id, inst.name)

# 3. Institution data: pass the institution UUID.
client = PolonClient(
    stored_refresh_token,  # a Token or just the refresh-token string
    institution="62b1bfdd-fc86-44b6-8f44-098cdc87f941",
    environment="prod",  # or "demo"
    on_token_refresh=save,
)
print(client.count("employees"))
for employee in client.employees():
    record = strip_identity_data(employee)
    ...
```

### API

| Name | Description |
|---|---|
| `login(username, password, totp, environment="prod", *, session=None, timeout=...) -> Token` | Password + OTP login. |
| `refresh(refresh_token, environment="prod", *, session=None, timeout=...) -> Token` | New access token (and possibly a new refresh token). |
| `Token` | Frozen dataclass: `access_token`, `refresh_token`, `expires_at`, `refresh_expires_at` (aware UTC, may be `None`), `environment`; `to_dict()` / `from_dict()`; secrets hidden from `repr()`. |
| `PolonClient(token, institution=None, *, environment=None, on_token_refresh=None, timeout=(10, 120), session=None)` | `token` is a `Token` or a refresh-token string. |
| `client.get(path, params=None, *, institution=True)` | Raw JSON. HTTP 401 → refresh and retry once. |
| `client.paginate(path_or_resource, params=None, *, page_size=100)` | Iterator of `Page(items, number, total_pages, total_items)`. |
| `client.iter_items(...)`, `client.records(name)`, `client.count(path_or_resource)` | Records one by one; record count. |
| `client.institutions() -> list[Institution]` | Institutions where the account has active roles. |
| `client.permissions()`, `client.main_institution()` | Raw JSON. |
| `client.employees()`, `client.projects()`, `client.patents()`, `client.artistic_achievements()` | Record iterators. |
| `RESOURCES`, `Resource.record_id(record)` | Known listing endpoints and their identifier keys. |
| `parse_page(response)` | `(items, total_pages, total_items)` from any supported page format. |
| `strip_identity_data(data)` | Copy without PESEL and identity document numbers. |
| `ENVIRONMENTS`, `PROD`, `DEMO` | `prod` = polon2.opi.org.pl, `demo` = polon2-demo.opi.org.pl. |

Endpoints:

| Resource | Path | Status |
|---|---|---|
| `employees` | `employees-api/v2.0/employees/find` | verified on production |
| `projects` | `projects-api/projects/v2` | from the OpenAPI spec, not yet verified |
| `patents` | `patents-api/patents` | from the OpenAPI spec, not yet verified |
| `artistic-achievements` | `arts-api/v1.0/artisticAchievements/find` | from the OpenAPI spec, not yet verified |

`institutions()`, `permissions()` and `main_institution()` are verified on
production. OpenAPI specifications of the modules are public at
`https://polon2.opi.org.pl/<module>-api/v3/api-docs` (modules: employees,
projects, patents, arts, institutions, users, …); anything there can be
fetched with `client.get()` / `client.paginate()`.

### Exceptions

```
PolonError
├── PolonLoginError        wrong username / password / OTP (.description)
├── PolonReloginRequired   refresh token missing, expired or revoked
├── PolonConnectionError   network error, timeout, TLS
├── PolonHTTPError         HTTP error (.status_code, .url, .body)
│   └── PolonPermissionError   401/403: no role in the module / institution
└── PolonFormatError       unexpected response structure
```

`ValueError` is raised for programming errors (unknown environment or
resource, an institution request without `institution=`).

## Personal data

POL-on returns **PESEL numbers and identity document numbers** of employees,
authors and creators. If you do not need them, remove them before storing
anything:

```python
from polon2_client import strip_identity_data

clean = strip_identity_data(record)  # works on nested dicts/lists, returns a copy
```

It removes `pesel`, `peselList`, `authorPesel`, `peselOrDocumentNumber`,
`documentNumber`, `identificationDocumentNumber`, `documentList`, and
`number` in objects that also have `documentType` (that is how employees-api
gives the document number — or the PESEL itself). See
`polon2_client/identity.py` for the reasoning.

## Command line

```bash
polon2 login                      # asks for username, password (hidden) and OTP code
polon2 institutions               # UUIDs and names; * = default institution
polon2 count employees            # number of employees of the default institution
polon2 --institution UUID count patents
polon2 get employees-api/v1.0/getMainInstitution
polon2 get --no-institution users-api/currentuser/permissions
polon2 get -p size=5 -p page=0 --strip-identity employees-api/v2.0/employees/find
polon2 logout                     # delete the local token file
polon2 --env demo login           # demo environment
```

The token is stored in `~/.config/polon2-client/token-<env>.json` (or
`$XDG_CONFIG_HOME/polon2-client/`, `--token-file`, `$POLON2_TOKEN_FILE`) with
mode `0600`; the refreshed token is written back after each use. If the
account has roles in exactly one institution, it becomes the default;
otherwise pass `--institution UUID` (or `$POLON2_INSTITUTION`, or
`polon2 --institution UUID login`). The tool never prints tokens or the
password. `polon2 get` prints the raw response — it may contain PESEL
numbers unless you add `--strip-identity`.

## Development

```bash
uv run pytest
uvx ruff check . && uvx ruff format --check .
```

Tests use an HTTP test double; they never contact the real API.

## Releasing

Releases use PyPI [Trusted Publishing](https://docs.pypi.org/trusted-publishers/)
(`.github/workflows/publish.yml`): no API token is stored anywhere.

- Dry run: Actions → *Publish* → *Run workflow*, tag `vX.Y.Z`, target `testpypi`.
- Release: bump `__version__` in `src/polon2_client/__init__.py`, update `CHANGELOG.md`, then
  `git tag vX.Y.Z && git push origin vX.Y.Z` — the tag publishes to PyPI.

The workflow fails if the tag does not match `__version__`.

## Po polsku

Klient API POL-on 2 (OPI): logowanie hasłem i kodem OTP do MCL OPI, refresh
token ważny 30 dni, nagłówek `institution`, stronicowanie, pracownicy,
projekty, patenty, osiągnięcia artystyczne, usuwanie numerów PESEL
i dokumentów (`strip_identity_data`) oraz polecenie `polon2`
(`polon2 login`, `polon2 count employees`). Używany przez
[BPP](https://github.com/iplweb/bpp). Komunikaty błędów są po angielsku —
aplikacja może je tłumaczyć na podstawie klasy wyjątku.

## License

MIT
