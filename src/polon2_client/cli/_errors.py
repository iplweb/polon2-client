"""Errors shown to the user (no traceback), with a hint and an exit code."""

from __future__ import annotations

import json

import click
from rich.markup import escape

from ..exceptions import (
    PolonConnectionError,
    PolonError,
    PolonFormatError,
    PolonHTTPError,
    PolonLoginError,
    PolonPermissionError,
    PolonReloginRequired,
)

#: Exit codes (also listed in ``polon2 --help``).
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_AUTH = 4
EXIT_INTERRUPTED = 130


class CliError(click.ClickException):
    """An error with an optional hint (what to run next)."""

    def __init__(self, message: str, *, hint: str | None = None, exit_code=EXIT_ERROR):
        super().__init__(message)
        self.hint = hint
        self.exit_code = exit_code

    def show(self, file=None) -> None:
        from ._output import err_console

        console = err_console()
        console.print(f"[bold red]error:[/] {escape(self.message)}")
        if self.hint:
            console.print(f"[yellow]hint:[/] {escape(self.hint)}")


def _api_message(body: str) -> str:
    """Short reason from a POL-on error body (several formats exist)."""
    try:
        data = json.loads(body)
    except ValueError:
        return body.strip()[:200]
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        for key in ("exception", "message", "error_description"):
            if isinstance(data.get(key), str):
                return data[key]
        rules = data.get("ruleskis")
        if isinstance(rules, list) and rules and isinstance(rules[0], dict):
            return str(rules[0].get("content") or rules[0].get("key"))
        if isinstance(error, str):
            return error
    if isinstance(data, list) and data and isinstance(data[0], str):
        return data[0]
    return str(data)[:200]


def explain(e: PolonError, env: str = "prod") -> CliError:
    """Turn a library exception into a :class:`CliError` with a hint."""
    from ._state import login_hint

    login = f"Run `{login_hint(env)}`."
    if isinstance(e, PolonReloginRequired):
        return CliError(
            "Your POL-on session has expired or was revoked.",
            hint=login,
            exit_code=EXIT_AUTH,
        )
    if isinstance(e, PolonLoginError):
        return CliError(
            f"MCL OPI rejected the login: {e.description or e}",
            hint="Check the username, the password and that the OTP code is the "
            "current one (codes change every 30 seconds).",
            exit_code=EXIT_AUTH,
        )
    if isinstance(e, PolonPermissionError):
        return CliError(
            f"POL-on refused access (HTTP {e.status_code}): {_api_message(e.body)}",
            hint="Your account may have no role in this module (e.g. *_PODGLAD) "
            "for the selected institution. Check `polon2 institutions current` "
            "or pass another --institution.",
        )
    if isinstance(e, PolonHTTPError):
        reason = _api_message(e.body)
        if e.status_code == 404:
            return CliError(f"Not found (HTTP 404): {reason}")
        if e.status_code == 426:
            return CliError(
                f"POL-on no longer serves this API version (HTTP 426): {reason}",
                hint="Use a newer version of the path (see "
                "`polon2 api modules` for the OpenAPI specifications).",
            )
        return CliError(f"POL-on returned HTTP {e.status_code}: {reason}")
    if isinstance(e, PolonConnectionError):
        return CliError(str(e), hint="Check the network connection and try again.")
    if isinstance(e, PolonFormatError):
        return CliError(f"Unexpected response from POL-on: {e}")
    return CliError(str(e))
