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

```bash
pip install polon2-client          # library + `polon2` command
uv add polon2-client
uvx polon2-client --help           # run the command without installing it
uv tool install polon2-client      # install the command for good
# the development version:
uv tool install --force git+https://github.com/iplweb/polon2-client@main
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
# MCL OPI rotates refresh tokens: the old one stops working after a refresh,
# and using it again revokes the session. Store every new token at once and
# never refresh the same token from two processes at the same time.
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
| `PolonClient(token, institution=None, *, environment=None, on_token_refresh=None, timeout=(10, 120), session=None, max_response_bytes=32 MiB, max_read_seconds=300)` | `token` is a `Token` or a refresh-token string. |
| `client.get(path, params=None, *, institution=True)` | Raw JSON. HTTP 401 → refresh and retry once. |
| `client.paginate(path_or_resource, params=None, *, page_size=100)` | Iterator of `Page(items, number, total_pages, total_items)`. |
| `client.iter_items(...)`, `client.records(name)`, `client.count(path_or_resource)` | Records one by one; record count. |
| `client.institutions() -> list[Institution]` | Institutions where the account has active roles. |
| `client.permissions()`, `client.main_institution()` | Raw JSON. |
| `client.employees(params=None)`, `client.projects(...)`, `client.patents(...)`, `client.artistic_achievements(...)` | Record iterators; `params` are the endpoint's filters. |
| `client.employee(id)`, `client.employments(id, *, all_institutions=False)`, `client.archive_employments(id)` | Employee details and employments. |
| `client.degrees_and_titles(id)`, `client.discipline_statements(id, *, archive=False)`, `client.managerial_functions(id, *, archive=False)` | Degrees and titles, discipline statements, managerial functions (raw JSON). |
| `client.project(id)`, `client.patent(id, patent_type=None)`, `client.patent_statements(id)`, `client.artistic_achievement(id)` | Single records. `patent()` detects the kind when `patent_type` is `None`. |
| `client.current_user()`, `client.disciplines(classification=None)` | Account data; discipline dictionary. |
| `RESOURCES`, `Resource.record_id(record)` | Known listing endpoints and their identifier keys. |
| `parse_page(response)` | `(items, total_pages, total_items)` from any supported page format. |
| `strip_identity_data(data)` | Copy without PESEL and identity document numbers. |
| `ENVIRONMENTS`, `PROD`, `DEMO` | `prod` = polon2.opi.org.pl, `demo` = polon2-demo.opi.org.pl. |

Endpoints:

| Resource | Path | Status |
|---|---|---|
| `employees` | `employees-api/v2.0/employees/find` | verified on production |
| `projects` | `projects-api/projects/v2` | verified on production |
| `patents` | `patents-api/patents` | verified on production |
| `artistic-achievements` | `arts-api/v1.0/artisticAchievements/find` | verified on production |

All single-record methods except `artistic_achievement()` (no record was
available to check it) are verified on production too. Old endpoint
versions answer HTTP 426 ("outdated REST version") — the client uses the
current ones. OpenAPI specifications of the modules are public at
`https://polon2.opi.org.pl/<module>-api/v3/api-docs` (modules: employees,
projects, patents, arts, institutions, users, …); anything there can be
fetched with `client.get()` / `client.paginate()`.

### Exceptions

```
PolonError
├── PolonLoginError        wrong username / password / OTP (.description)
├── PolonReloginRequired   refresh token missing, expired or revoked
├── PolonConnectionError   network error, timeout, TLS, body read too slowly
├── PolonHTTPError         HTTP error or redirect (.status_code, .url, .body)
│   └── PolonPermissionError   401/403: no role in the module / institution
└── PolonFormatError       unexpected response structure
    └── PolonResponseTooLarge  response over the size limit (.url, .limit, .size)
```

Responses are read in chunks with a size limit, so a broken or hostile
server cannot exhaust memory: 64 KiB for the MCL OPI token endpoint
(`MAX_TOKEN_RESPONSE_BYTES`) and 32 MiB per API response
(`PolonClient(max_response_bytes=...)`, default
`DEFAULT_MAX_RESPONSE_BYTES`; a page of 1000 employees is well below
that). A too-large `Content-Length` is refused before reading.
Reading one body may take at most 30 s (token endpoint,
`MAX_TOKEN_READ_SECONDS`) or 300 s (API, `PolonClient(max_read_seconds=...)`,
default `DEFAULT_MAX_READ_SECONDS`), however steadily the data trickles in;
the `timeout` only bounds the wait for the next piece of data (and is all
that bounds the status line and headers).
Redirects (HTTP 3xx) are never followed — they raise `PolonHTTPError`
without their body being read — so a password, OTP code or token is never
sent anywhere but the configured URLs. JSON that is not the expected shape
(wrong types of tokens, counts or lists, nesting deeper than 100 levels)
raises `PolonFormatError`.
Server text quoted in exceptions (`PolonLoginError.description`,
`PolonHTTPError.body`, message snippets) has control characters replaced
with spaces and is cut to 300 / 2000 characters.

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

`polon2` is organised like `gh`: *noun → verb*. Every command has `--help`
with examples; `polon2` alone lists the commands.

```console
$ polon2 auth login
MCL OPI username: jan.kowalski@uczelnia.edu.pl
Password:
OTP code: 123456
You have roles in several institutions:
   1. Akademia Przykładowa  62b1bfdd-…
   2. Uniwersytet Przykładowy  1c0f…
Default institution (number): 1
✓ Logged in to POL-on (prod). Session valid until 2027-01-10 18:17 CET (renewed on every use).
✓ Default institution: Akademia Przykładowa

$ polon2 people count
220

$ polon2 people list --limit 3
 employeeId                            surname    name    birthYear  employeeType
 ───────────────────────────────────────────────────────────────────────────────
 5d2f0c1e-1111-4222-8333-944455556666  Kowalski   Jan     1970       EMPLOYEE
 …
Showing 3 of 220 employees. Use --limit N or --all to see more.

$ polon2 people disciplines 5d2f0c1e-1111-4222-8333-944455556666
 institution       statementFrom  discipline1              shares
 ─────────────────────────────────────────────────────────────────────────────
 Akademia …        2023-10-01     inżynieria środowiska…   100% from 2023-10-01
```

(Names above are made up.)

### Commands

| Command | What it does |
|---|---|
| `polon2 auth login` | Log in: username, password, OTP code. Stores only the refresh token. |
| `polon2 auth status` | Who is logged in, environment, until when the session is valid, default institution. |
| `polon2 auth refresh` | Renew the session now (normally automatic). |
| `polon2 auth logout` | Delete the local token file. |
| `polon2 institutions list` | Institutions where you have roles (`*` = default). Also `polon2 institutions`. |
| `polon2 institutions use [UUID\|NUMBER\|NAME]` | Choose the default institution (pick from a list without an argument). |
| `polon2 institutions current` | The institution in use and its main institution. |
| `polon2 people list\|search\|count\|export\|get` | Employees (employees-api). |
| `polon2 people employments ID` | Employments here, `--all-institutions`, or `--archive`. |
| `polon2 people degrees ID` | Professional titles, academic degrees and titles. |
| `polon2 people disciplines ID` | Discipline statements: disciplines and their share of working time (`--archive`). |
| `polon2 people functions ID` | Managerial functions (`--archive`). |
| `polon2 projects list\|search\|count\|export\|get` | Research projects (projects-api). |
| `polon2 patents list\|search\|count\|export\|get` | Patents, utility models, plant breeders' rights (patents-api). |
| `polon2 patents statements ID` | Creators (employees, doctoral candidates) and their disciplines. |
| `polon2 arts list\|search\|count\|export\|get` | Artistic achievements (arts-api). |
| `polon2 dict disciplines` | Scientific disciplines with codes and domains. |
| `polon2 api get PATH [-p KEY=VALUE]` | Raw GET of any endpoint (`--paginate`, `--no-institution`, `--strip-identity`). |
| `polon2 api modules` | API modules and their OpenAPI specifications. |
| `polon2 completion bash\|zsh\|fish` | Shell completion script. |

All commands only **read** data (HTTP GET); nothing is ever written to POL-on.

### Listing options

```bash
polon2 people list --limit 10                    # default: 30 records
polon2 people list --all -o csv > people.csv     # every page
polon2 people list --from 2022-01-01 --to 2025-12-31 --all   # employed in a period
polon2 people list --other managerial-function -c surname,name,birthYear
polon2 people search "Jan Kowalski"
polon2 projects list --from 2023-01-01 --sort projectTitle,asc
polon2 patents count --type utility-model
polon2 people export --file people.jsonl         # all records, JSON Lines
polon2 people list -f position=7                 # any other API query parameter
```

- `-o/--output`: `table` (default on a terminal, coloured), `tsv` (default
  when piped: tab-separated, no header — easy to `cut`/`awk`), `csv`, `json`,
  `jsonl`. `get` commands print JSON (`-o table` for one row per field).
- `-c/--columns`: comma-separated, dotted paths (`discipline1Code`,
  `personalData.surname`). With `json`/`jsonl` only these fields are written.
- `-L/--limit N`, `--all`: listings fetch pages of up to 100 records until the
  limit.
- `--sort FIELD[,asc|desc]` is passed to the API.

### Global options

`--env prod|demo`, `-i/--institution UUID` and `--token-file PATH` work
before the command (`polon2 -i UUID people count`); `--env` and
`-i/--institution` also after it (`polon2 people count -i UUID`).
Environment variables: `POLON2_ENV`, `POLON2_INSTITUTION`,
`POLON2_TOKEN_FILE`, `POLON2_USERNAME`; `NO_COLOR` turns colours off.

### Shell completion

```bash
echo 'eval "$(polon2 completion bash)"' >> ~/.bashrc
echo 'eval "$(polon2 completion zsh)"' >> ~/.zshrc
polon2 completion fish > ~/.config/fish/completions/polon2.fish
```

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | error: HTTP error from POL-on (403, 404, …), network, unexpected response |
| 2 | usage or configuration error (bad option, no institution chosen) |
| 4 | not logged in, or the session expired — run `polon2 auth login` |
| 130 | interrupted |

### Token file and privacy

The token is stored in `~/.config/polon2-client/token-<env>.json` (or
`$XDG_CONFIG_HOME/polon2-client/`, `--token-file`, `$POLON2_TOKEN_FILE`) with
mode `0600`, together with the default institution; the format is the same
as in 0.1.x. The refreshed token is written back after each use, under a
file lock: MCL OPI rotates refresh tokens and **revokes the whole session
when an old refresh token is used again**, so two `polon2` processes must not
refresh at the same time. For the same reason do not copy the token file to
another machine and keep using both copies.

The tool never prints tokens or the password. `people`, `patents` and `arts`
commands remove PESEL and identity document numbers from the output unless
you pass `--with-identity`; `polon2 api get` prints raw responses unless you
add `--strip-identity`.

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
(`polon2 auth login`, `polon2 institutions use`, `polon2 people list`,
`polon2 people disciplines ID`, `polon2 api get …`). Używany przez
[BPP](https://github.com/iplweb/bpp). Komunikaty błędów są po angielsku —
aplikacja może je tłumaczyć na podstawie klasy wyjątku.

## License

MIT
