"""``polon2`` command line tool.

The token is stored in ``$XDG_CONFIG_HOME/polon2-client/token-<env>.json``
(default ``~/.config/polon2-client/``) with mode 0600. The tool never prints
tokens nor the password.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import tempfile
from pathlib import Path

import requests

from . import __version__
from .auth import ENVIRONMENTS, PROD, Token, login
from .client import PolonClient
from .exceptions import PolonError
from .identity import strip_identity_data
from .resources import RESOURCES

#: Factory of HTTP sessions (replaced in tests).
session_factory = requests.Session


class CliError(Exception):
    """An error reported to the user without a traceback."""


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "polon2-client"


def token_path(args) -> Path:
    if args.token_file:
        return Path(args.token_file)
    if os.environ.get("POLON2_TOKEN_FILE"):
        return Path(os.environ["POLON2_TOKEN_FILE"])
    return config_dir() / f"token-{args.env}.json"


def save_state(path: Path, token: Token, institution: str | None) -> None:
    """Write the token file atomically with mode 0600."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = {"token": token.to_dict(), "institution": institution}
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".token-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_state(path: Path) -> tuple[Token, str | None]:
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise CliError(
            f"Not logged in ({path} does not exist) — run `polon2 login`."
        ) from None
    except ValueError as e:
        raise CliError(
            f"Token file {path} is damaged ({e}) — run `polon2 login`."
        ) from e
    try:
        return Token.from_dict(data["token"]), data.get("institution")
    except (KeyError, TypeError, ValueError) as e:
        raise CliError(
            f"Token file {path} is damaged ({e!r}) — run `polon2 login`."
        ) from e


def make_client(args) -> tuple[PolonClient, str | None]:
    """Client from the stored token; new tokens are written back."""
    path = token_path(args)
    token, stored_institution = load_state(path)
    if token.environment != args.env:
        raise CliError(
            f"{path} holds a token for {token.environment!r}, not {args.env!r}."
        )
    institution = (
        args.institution or os.environ.get("POLON2_INSTITUTION") or stored_institution
    )
    client = PolonClient(
        token,
        institution=institution,
        on_token_refresh=lambda t: save_state(path, t, stored_institution),
        session=session_factory(),
    )
    return client, institution


def require_institution(institution):
    if not institution:
        raise CliError(
            "No institution selected — pass --institution UUID "
            "(list: `polon2 institutions`) or `polon2 --institution UUID login`."
        )


def fmt_time(dt):
    return dt.astimezone().strftime("%Y-%m-%d %H:%M %Z") if dt else "unknown"


def cmd_login(args, out):
    username = args.username or input("MCL OPI username: ").strip()
    password = getpass.getpass("Password: ")
    totp = input("OTP code: ").strip()
    if not (username and password and totp):
        raise CliError("Username, password and OTP code are required.")
    session = session_factory()
    token = login(username, password, totp, args.env, session=session)
    path = token_path(args)
    institution = args.institution
    save_state(path, token, institution)

    client = PolonClient(
        token,
        on_token_refresh=lambda t: save_state(path, t, institution),
        session=session,
    )
    institutions = client.institutions()
    if institution is None and len(institutions) == 1:
        institution = institutions[0].id
    token = client.token
    save_state(path, token, institution)

    print(
        f"Logged in to POL-on ({args.env}). Token saved to {path} "
        f"(refresh token valid until {fmt_time(token.refresh_expires_at)}).",
        file=out,
    )
    if institutions:
        print("Institutions with active roles:", file=out)
        for i in institutions:
            mark = "*" if i.id == institution else " "
            print(f" {mark} {i.id}  {i.name}", file=out)
        if institution is None:
            print(
                "Choose one: `polon2 --institution UUID login` (default) or "
                "--institution UUID per command.",
                file=out,
            )
    else:
        print("The account has no active role in any institution.", file=out)


def cmd_logout(args, out):
    path = token_path(args)
    try:
        path.unlink()
    except FileNotFoundError:
        print(f"Not logged in ({path} does not exist).", file=out)
        return
    print(f"Removed {path}.", file=out)


def cmd_institutions(args, out):
    client, institution = make_client(args)
    for i in client.institutions():
        mark = "*" if i.id == institution else " "
        print(f"{mark} {i.id}  {i.name}", file=out)


def parse_params(pairs):
    params = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep:
            raise CliError(f"Parameter {pair!r} is not KEY=VALUE.")
        params[key] = value
    return params


def cmd_get(args, out):
    client, institution = make_client(args)
    if not args.no_institution:
        require_institution(institution)
    data = client.get(
        args.path, parse_params(args.param), institution=not args.no_institution
    )
    if args.strip_identity:
        data = strip_identity_data(data)
    json.dump(data, out, indent=2, ensure_ascii=False)
    out.write("\n")


def cmd_count(args, out):
    client, institution = make_client(args)
    require_institution(institution)
    print(client.count(RESOURCES[args.resource]), file=out)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="polon2",
        description="POL-on 2 API client. Log in once with `polon2 login` "
        "(password + OTP); the refresh token is valid for 30 days since its "
        "last use.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--env",
        choices=list(ENVIRONMENTS),
        default=os.environ.get("POLON2_ENV", PROD),
        help="POL-on environment (default: prod, or $POLON2_ENV).",
    )
    parser.add_argument(
        "--institution",
        metavar="UUID",
        help="Institution UUID for the 'institution' header "
        "(default: $POLON2_INSTITUTION or the one chosen at login).",
    )
    parser.add_argument(
        "--token-file",
        metavar="PATH",
        help="Token file (default: $POLON2_TOKEN_FILE or "
        "~/.config/polon2-client/token-<env>.json).",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser(
        "login",
        help="log in with password and OTP code, store the token",
        description="Asks for the password and the OTP code and stores the "
        "token (mode 0600). With one institution it becomes the default.",
    )
    p.add_argument("--username", "-u", help="MCL OPI username (asked if omitted)")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("logout", help="delete the stored token file")
    p.set_defaults(func=cmd_logout)

    p = sub.add_parser("institutions", help="list institutions with active roles")
    p.set_defaults(func=cmd_institutions)

    p = sub.add_parser(
        "get",
        help="GET an API path and print raw JSON",
        description="Prints the raw JSON response. WARNING: it may contain "
        "PESEL and identity document numbers; use --strip-identity to remove "
        "them.",
    )
    p.add_argument("path", help="e.g. employees-api/v1.0/getMainInstitution")
    p.add_argument(
        "-p",
        "--param",
        action="append",
        metavar="KEY=VALUE",
        help="query parameter (repeatable)",
    )
    p.add_argument(
        "--no-institution",
        action="store_true",
        help="do not send the 'institution' header (account-level endpoints)",
    )
    p.add_argument(
        "--strip-identity",
        action="store_true",
        help="remove PESEL and identity document numbers from the output",
    )
    p.set_defaults(func=cmd_get)

    p = sub.add_parser("count", help="number of records of a resource")
    p.add_argument("resource", choices=list(RESOURCES))
    p.set_defaults(func=cmd_count)
    return parser


def main(argv=None, out=None) -> int:
    out = out or sys.stdout
    args = build_parser().parse_args(argv)
    try:
        args.func(args, out)
    except (CliError, PolonError) as e:
        print(f"polon2: error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
