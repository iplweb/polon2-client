# Changelog

## 0.2.0 — 2026-12-11

### Command line — rebuilt

- `polon2` is now a *noun → verb* tool built on `click` + `rich`:
  `auth login|logout|status|refresh`, `institutions list|use|current`,
  `people list|search|count|export|get|employments|degrees|disciplines|functions`,
  `projects …`, `patents … statements`, `arts …`, `dict disciplines`,
  `api get|modules`, `completion bash|zsh|fish`.
- Help with examples for every command; `polon2` alone shows the help;
  "did you mean" for mistyped commands; hints on errors (not logged in →
  `polon2 auth login`, no institution → `polon2 institutions use`, 403 →
  missing role); exit codes 0/1/2/4/130.
- Output: tables on a terminal, TSV when piped, `-o csv|json|jsonl`,
  `-c/--columns`, `--limit`/`--all` with automatic paging, `--sort`, filters
  (`--surname`, `--from/--to`, `--type`, … and `-f KEY=VALUE`).
- PESEL and identity document numbers are removed from `people`, `patents`
  and `arts` output unless `--with-identity`.
- The default institution is chosen with `polon2 institutions use` (UUID,
  number or part of the name, or interactively) and kept next to the token.
- Token refreshes are serialised with a file lock and re-read the token
  file first: MCL OPI rotates refresh tokens and revokes the session when
  an old one is used again, so two parallel `polon2` calls could log the
  user out.
- The token file format is unchanged (0.1.x files keep working).
- **Breaking:** `polon2 login`, `logout`, `get` and `count` are deprecated
  hidden aliases (with a warning) of `auth login`, `auth logout`, `api get`
  and `<resource> count`; they will be removed. `polon2 institutions` still
  lists institutions.
- `uvx polon2-client` works (a `polon2-client` alias of the `polon2`
  command).

### Library

- New dependencies: `click>=8.1`, `rich>=13` (for the command line).
- New read-only methods: `employee()`, `employments()`,
  `archive_employments()`, `degrees_and_titles()`, `discipline_statements()`,
  `managerial_functions()`, `project()`, `patent()` (detects the kind),
  `patent_statements()`, `artistic_achievement()`, `current_user()`,
  `disciplines()`.
- `employees()`, `projects()`, `patents()`, `artistic_achievements()` and
  `records()` accept the endpoint's filters as `params`.
- `PATENT_TYPES` in `polon2_client.resources`; projects, patents and
  artistic achievements are now marked as verified on production.
- Documented that MCL OPI rotates refresh tokens and revokes the session on
  reuse of an old one.

## 0.1.1 — 2026-12-11

- `institutions()` (and `polon2 login` / `polon2 institutions`): read the
  list from `content`, the format production returns for
  `Accept: application/json`. 0.1.0 reported "no active role in any
  institution" for every account.

## 0.1.0 — 2026-12-11

- First release, extracted from the `polon_api` app of
  [BPP](https://github.com/iplweb/bpp).
- `login()` (password + OTP, `offline_access`) and `refresh()` returning a
  `Token` with aware UTC expiry times.
- `PolonClient`: `get()` with refresh-and-retry on HTTP 401, `paginate()`
  over Spring `content`/`page`, HAL `_embedded` and arts-api
  `content`/`total` formats, `count()`, `institutions()`, `permissions()`,
  `main_institution()`, `employees()`, `projects()`, `patents()`,
  `artistic_achievements()`.
- `strip_identity_data()` — removes PESEL and identity document numbers.
- Exception hierarchy under `PolonError`.
- `polon2` CLI: `login`, `logout`, `institutions`, `get`, `count`.
