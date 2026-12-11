"""Shared pieces of the commands: the group class, common options, helpers."""

from __future__ import annotations

import difflib
from collections.abc import Callable

import click

from ..auth import ENVIRONMENTS
from ._state import app

CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"], "max_content_width": 100}


def examples(*lines: str) -> str:
    """An ``Examples:`` epilog that click does not re-wrap."""
    return "\b\nExamples:\n" + "\n".join(f"  {line}" for line in lines)


class Group(click.Group):
    """A group that keeps commands in definition order, accepts hidden
    aliases and suggests a command for a typo."""

    def __init__(self, *args, aliases: dict[str, str] | None = None, **kwargs):
        kwargs.setdefault("context_settings", CONTEXT_SETTINGS)
        super().__init__(*args, **kwargs)
        self.aliases = aliases or {}

    def list_commands(self, ctx):
        return list(self.commands)

    def get_command(self, ctx, cmd_name):
        return super().get_command(ctx, self.aliases.get(cmd_name, cmd_name))

    def resolve_command(self, ctx, args):
        name = args[0] if args else ""
        if (
            name
            and not ctx.resilient_parsing
            and not name.startswith("-")
            and self.get_command(ctx, name) is None
        ):
            visible = [
                n for n in self.list_commands(ctx) if not self.commands[n].hidden
            ]
            close = difflib.get_close_matches(name, visible + list(self.aliases), n=3)
            message = f"No such command '{name}'."
            if close:
                message += " Did you mean " + " or ".join(f"'{c}'" for c in close) + "?"
            else:
                message += " Commands: " + ", ".join(visible) + "."
            ctx.fail(message)
        return super().resolve_command(ctx, args)

    def command(self, *args, **kwargs):
        kwargs.setdefault("context_settings", CONTEXT_SETTINGS)
        return super().command(*args, **kwargs)

    def group(self, *args, **kwargs):
        kwargs.setdefault("cls", Group)
        return super().group(*args, **kwargs)


def _set_institution(ctx, param, value):
    if value:
        app(ctx).institution_override = value
    return value


def _set_env(ctx, param, value):
    if value:
        app(ctx).env = value
    return value


def target_options(f: Callable) -> Callable:
    """``--institution`` and ``--env`` accepted after the command name too
    (``polon2 people list -i UUID``), not only before it."""
    f = click.option(
        "-i",
        "--institution",
        "target_institution",
        metavar="UUID",
        expose_value=False,
        callback=_set_institution,
        help="Institution for this command (default: `polon2 institutions use`).",
    )(f)
    f = click.option(
        "--env",
        "target_env",
        type=click.Choice(list(ENVIRONMENTS)),
        expose_value=False,
        callback=_set_env,
        help="POL-on environment for this command.",
    )(f)
    return f


def parse_pairs(pairs, option: str = "--param") -> dict:
    """``KEY=VALUE`` pairs → dict; a repeated key gives a list."""
    params: dict = {}
    for pair in pairs or ():
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise click.BadParameter(f"{pair!r} is not KEY=VALUE", param_hint=option)
        if key in params:
            old = params[key]
            params[key] = [*old, value] if isinstance(old, list) else [old, value]
        else:
            params[key] = value
    return params
