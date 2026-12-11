"""Token file and the context shared by all commands.

The token file is ``$XDG_CONFIG_HOME/polon2-client/token-<env>.json``
(default ``~/.config/polon2-client/``), mode 0600, in the 0.1.x format::

    {"token": {<Token.to_dict()>}, "institution": "<UUID or null>"}

so 0.1.x and 0.2.x read each other's files. ``institution`` is the default
institution chosen with ``polon2 institutions use``.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: no advisory locks, see token_lock()
    fcntl = None

import click
import requests

from ..auth import PROD, Token
from ..client import REFRESH_MARGIN, PolonClient
from ._errors import (
    EXIT_AUTH,
    EXIT_USAGE,
    CliError,
)

#: Factory of HTTP sessions (replaced in tests).
session_factory = requests.Session


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "polon2-client"


def default_token_path(env: str) -> Path:
    return config_dir() / f"token-{env}.json"


def login_hint(env: str) -> str:
    return "polon2 auth login" + ("" if env == PROD else f" --env {env}")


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


def read_state(path: Path, env: str) -> tuple[Token, str | None]:
    """Token and default institution from the token file.

    :raises CliError: not logged in (exit code 4) or a damaged file.
    """
    hint = f"Run `{login_hint(env)}`."
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise CliError(
            f"You are not logged in to POL-on ({env}).",
            hint=hint,
            exit_code=EXIT_AUTH,
        ) from None
    except ValueError as e:
        raise CliError(
            f"The token file {path} is damaged ({e}).", hint=hint, exit_code=EXIT_AUTH
        ) from e
    try:
        return Token.from_dict(data["token"]), data.get("institution")
    except (KeyError, TypeError, ValueError) as e:
        raise CliError(
            f"The token file {path} is damaged ({e!r}).",
            hint=hint,
            exit_code=EXIT_AUTH,
        ) from e


def stored_institution(path: Path) -> str | None:
    """Default institution from the token file, ``None`` if there is none."""
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    return data.get("institution") if isinstance(data, dict) else None


@contextlib.contextmanager
def token_lock(path: Path) -> Iterator[None]:
    """Exclusive lock serialising token refreshes between ``polon2`` processes.

    MCL OPI rotates refresh tokens and treats a second use of an old one as
    token theft: it revokes the whole session. Two commands refreshing at
    the same time with the same refresh token would log the user out, so a
    refresh happens under this lock and re-reads the file first.
    """
    if fcntl is None:
        yield
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


class FileTokenClient(PolonClient):
    """A client whose token refresh is coordinated through the token file."""

    def __init__(self, *args, token_path: Path, env: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.token_path = token_path
        self.env_name = env

    def refresh(self) -> Token:
        with token_lock(self.token_path):
            try:
                stored, _ = read_state(self.token_path, self.env_name)
            except CliError:
                stored = None  # file removed meanwhile: refresh what we hold
            if (
                stored is not None
                and stored.refresh_token != self.refresh_token
                and not stored.is_expired(REFRESH_MARGIN)
            ):
                # Another process has just refreshed: use its token; ours
                # is no longer valid.
                self._token = stored
                self.refresh_token = stored.refresh_token
                return stored
            if stored is not None and stored.refresh_token != self.refresh_token:
                self.refresh_token = stored.refresh_token
            return super().refresh()


@dataclass
class AppContext:
    """Global options plus a lazily created :class:`PolonClient`."""

    env: str = PROD
    institution_override: str | None = None
    token_file: str | None = None
    _client: PolonClient | None = field(default=None, repr=False)

    @property
    def token_path(self) -> Path:
        if self.token_file:
            return Path(self.token_file).expanduser()
        return default_token_path(self.env)

    def state(self) -> tuple[Token, str | None]:
        token, institution = read_state(self.token_path, self.env)
        if token.environment != self.env:
            raise CliError(
                f"{self.token_path} holds a token for {token.environment!r}, "
                f"not {self.env!r}.",
                hint=f"Use --env {token.environment} or another --token-file.",
                exit_code=EXIT_USAGE,
            )
        return token, institution

    def save_token(self, token: Token) -> None:
        """Store a (refreshed) token, keeping the default institution."""
        save_state(self.token_path, token, stored_institution(self.token_path))

    def set_institution(self, institution: str | None) -> None:
        with token_lock(self.token_path):
            token, _ = self.state()
            save_state(self.token_path, token, institution)

    def client(self) -> PolonClient:
        """Client for the stored token; refreshed tokens are written back."""
        if self._client is None:
            token, institution = self.state()
            self._client = FileTokenClient(
                token,
                institution=self.institution_override or institution,
                on_token_refresh=self.save_token,
                session=session_factory(),
                token_path=self.token_path,
                env=self.env,
            )
        return self._client

    def institution_client(self) -> PolonClient:
        """Like :meth:`client`, but an institution must be chosen."""
        client = self.client()
        if not client.institution:
            raise CliError(
                "No institution selected.",
                hint="Choose the default one with `polon2 institutions use` "
                "(list: `polon2 institutions list`), or pass --institution UUID.",
                exit_code=EXIT_USAGE,
            )
        return client


def app(ctx: click.Context | None = None) -> AppContext:
    ctx = ctx or click.get_current_context()
    obj = ctx.find_object(AppContext)
    if obj is None:  # a command invoked outside of the root group (tests)
        obj = ctx.ensure_object(AppContext)
    return obj
