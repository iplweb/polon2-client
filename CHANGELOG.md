# Changelog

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
