"""Root group, ``auth``, ``institutions``, ``api``, ``completion``."""

from __future__ import annotations

import sys
from datetime import UTC, datetime

import click
from rich.markup import escape

from .. import __version__
from ..auth import ENVIRONMENTS, PROD, get_environment, login
from ..client import Institution, PolonClient
from ..exceptions import PolonError, PolonReloginRequired
from ..identity import strip_identity_data
from . import _state
from ._common import CONTEXT_SETTINGS, Group, examples, parse_pairs, target_options
from ._errors import EXIT_AUTH, EXIT_INTERRUPTED, EXIT_USAGE, CliError, explain
from ._output import (
    LIST_FORMATS,
    emit_object,
    emit_records,
    err_console,
    info,
    out_console,
    warn,
)
from ._resources import RESOURCE_SPECS, arts, dictionaries, patents, people, projects
from ._state import AppContext, app, save_state, stored_institution

ROOT_HELP = """Command line client for the POL-on 2 API (OPI) — read data of your
institution: employees, research projects, patents, artistic achievements.

Log in once with a password and an OTP code; the session lasts 30 days since
its last use. Choose the institution once with `polon2 institutions use`.
"""

ROOT_EPILOG = (
    examples(
        "polon2 auth login                     # password + OTP code",
        "polon2 institutions use               # choose the default institution",
        "polon2 people list --limit 10",
        "polon2 people search Kowalski",
        "polon2 people disciplines EMPLOYEE_ID # discipline statements",
        "polon2 projects count",
        "polon2 api get employees-api/v1.0/getMainInstitution",
    )
    + "\n\n\b\nExit codes:\n  0  success\n  1  error (API, network, not found)\n"
    "  2  usage or configuration error (e.g. no institution chosen)\n"
    "  4  not logged in / session expired\n  130  interrupted"
    + "\n\nEnvironment: POLON2_ENV, POLON2_INSTITUTION, POLON2_TOKEN_FILE, NO_COLOR."
)


@click.group(
    cls=Group,
    help=ROOT_HELP,
    epilog=ROOT_EPILOG,
    no_args_is_help=True,
    context_settings=CONTEXT_SETTINGS,
    aliases={"employees": "people", "artistic-achievements": "arts"},
)
@click.version_option(
    __version__, "-V", "--version", prog_name="polon2", message="%(prog)s %(version)s"
)
@click.option(
    "--env",
    type=click.Choice(list(ENVIRONMENTS)),
    default=PROD,
    envvar="POLON2_ENV",
    show_default=True,
    help="POL-on environment: prod (polon2.opi.org.pl) or demo.",
)
@click.option(
    "-i",
    "--institution",
    metavar="UUID",
    envvar="POLON2_INSTITUTION",
    help="Institution for this call (default: the one chosen with "
    "`polon2 institutions use`).",
)
@click.option(
    "--token-file",
    metavar="PATH",
    envvar="POLON2_TOKEN_FILE",
    help="Token file [default: ~/.config/polon2-client/token-<env>.json].",
)
@click.pass_context
def cli(ctx, env, institution, token_file):
    ctx.obj = AppContext(
        env=env, institution_override=institution, token_file=token_file
    )
    _current["env"] = env


#: Environment of the running command, for error hints.
_current = {"env": PROD}


# --- auth ---


@cli.group(
    help="Log in to POL-on (MCL OPI), check or end the session.",
    short_help="Log in, log out, session status.",
    no_args_is_help=True,
    epilog=examples(
        "polon2 auth login",
        "polon2 auth status",
        "polon2 auth refresh",
        "polon2 auth logout",
    ),
)
def auth():
    pass


def fmt_time(dt: datetime | None) -> str:
    return dt.astimezone().strftime("%Y-%m-%d %H:%M %Z") if dt else "unknown"


def fmt_left(dt: datetime | None) -> str:
    if dt is None:
        return ""
    seconds = (dt - datetime.now(UTC)).total_seconds()
    if seconds <= 0:
        return "expired"
    if seconds >= 2 * 86400:
        return f"{int(seconds // 86400)} days left"
    if seconds >= 3600:
        return f"{int(seconds // 3600)} h left"
    return f"{max(1, int(seconds // 60))} min left"


def choose_institution(institutions: list[Institution], current: str | None) -> str:
    console = err_console()
    for n, inst in enumerate(institutions, 1):
        mark = "*" if inst.id == current else " "
        console.print(f" {mark} [bold]{n}[/]. {escape(inst.name)}  [dim]{inst.id}[/]")
    number = click.prompt(
        "Default institution (number)",
        type=click.IntRange(1, len(institutions)),
        err=True,
    )
    return institutions[number - 1].id


def print_institutions(institutions, default):
    console = err_console()
    for inst in institutions:
        mark = "[green]*[/]" if inst.id == default else " "
        console.print(f" {mark} {escape(inst.name)}  [dim]{inst.id}[/]")


@auth.command(
    "login",
    help="Log in with your MCL OPI username, password and the current OTP code "
    "from your authenticator app. Only the refresh token is stored (mode 0600) "
    "— never the password.",
    epilog=examples(
        "polon2 auth login",
        "polon2 auth login -u jan.kowalski@uczelnia.edu.pl",
        "polon2 auth login --env demo",
        "pass show mcl | polon2 auth login -u USER --password-stdin --otp 123456",
    ),
)
@click.option("-u", "--username", envvar="POLON2_USERNAME", help="MCL OPI username.")
@click.option(
    "--password-stdin", is_flag=True, help="Read the password from standard input."
)
@click.option("--otp", metavar="CODE", help="Current OTP code (asked if omitted).")
@target_options
def auth_login(username, password_stdin, otp):
    ctx = app()
    username = username or click.prompt("MCL OPI username", err=True).strip()
    if password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = click.prompt("Password", hide_input=True, err=True)
    otp = (otp or click.prompt("OTP code", err=True)).strip()
    if not (username and password and otp):
        raise CliError(
            "Username, password and OTP code are required.", exit_code=EXIT_USAGE
        )
    session = _state.session_factory()
    token = login(username, password, otp, ctx.env, session=session)
    path = ctx.token_path
    institution = ctx.institution_override or stored_institution(path)
    save_state(path, token, institution)

    client = PolonClient(
        token,
        on_token_refresh=lambda t: save_state(path, t, institution),
        session=session,
    )
    institutions = client.institutions()
    ids = [i.id for i in institutions]
    if institution not in ids:
        institution = None
        if len(institutions) == 1:
            institution = ids[0]
        elif len(institutions) > 1 and sys.stdin.isatty():
            err_console().print("You have roles in several institutions:")
            institution = choose_institution(institutions, None)
    save_state(path, client.token, institution)

    console = err_console()
    console.print(
        f"[green]✓[/] Logged in to POL-on ({ctx.env}). Session valid until "
        f"{fmt_time(client.token.refresh_expires_at)} (renewed on every use)."
    )
    if not institutions:
        warn("The account has no active role in any institution.")
    elif institution:
        name = next(i.name for i in institutions if i.id == institution)
        console.print(f"[green]✓[/] Default institution: {escape(name)}")
    else:
        print_institutions(institutions, None)
        console.print(
            "[yellow]hint:[/] choose the default institution with "
            "`polon2 institutions use`."
        )


@auth.command(
    "logout",
    help="Forget the session: delete the local token file. (The server-side "
    "session then expires on its own after 30 days.)",
    epilog=examples("polon2 auth logout", "polon2 auth logout --env demo"),
)
@target_options
def auth_logout():
    path = app().token_path
    try:
        path.unlink()
    except FileNotFoundError:
        info(f"Not logged in ({path} does not exist).")
        return
    err_console().print(f"[green]✓[/] Logged out ({path} deleted).")


@auth.command(
    "status",
    help="Show who is logged in, to which environment, until when the session "
    "is valid and the default institution. Never prints tokens.",
    epilog=examples("polon2 auth status", "polon2 auth status --offline"),
)
@click.option("--offline", is_flag=True, help="Only read the token file; no network.")
@target_options
def auth_status(offline):
    ctx = app()
    token, institution = ctx.state()
    chosen = ctx.institution_override or institution
    username = names = None
    if not offline:
        client = ctx.client()
        try:
            user = client.current_user()
            institutions = client.institutions()
        except PolonReloginRequired as e:
            raise CliError(
                "The session has expired or was revoked.",
                hint=f"Run `{_state.login_hint(ctx.env)}`.",
                exit_code=EXIT_AUTH,
            ) from e
        token = client.token or token
        data = user.get("data") if isinstance(user, dict) else None
        username = data.get("username") if isinstance(data, dict) else None
        names = {i.id: i.name for i in institutions}

    console = out_console()
    env = get_environment(ctx.env)
    console.print(f"[bold]POL-on 2[/] ({ctx.env}) — {env.api_url}")
    if username is not None:
        console.print(f"  Logged in as:    [green]{escape(username)}[/]")
    console.print(f"  Token file:      {ctx.token_path}")
    console.print(
        f"  Session valid:   until {fmt_time(token.refresh_expires_at)} "
        f"[dim]({fmt_left(token.refresh_expires_at)}; renewed on every use)[/]"
    )
    access = (
        "expired — renewed automatically"
        if token.is_expired()
        else f"valid until {fmt_time(token.expires_at)}"
    )
    console.print(f"  Access token:    {access}")
    if not chosen:
        console.print(
            "  Institution:     [yellow]none selected[/] — run "
            "`polon2 institutions use`"
        )
    elif names is None:
        console.print(f"  Institution:     {chosen}")
    else:
        name = names.get(chosen, "(no active role in it!)")
        console.print(f"  Institution:     {escape(name)} [dim]{chosen}[/]")
    if names is not None:
        console.print(f"  Roles in:        {len(names)} institution(s)")


@auth.command(
    "refresh",
    help="Renew the session now (normally done automatically) and show the "
    "new expiry time.",
    epilog=examples("polon2 auth refresh"),
)
@target_options
def auth_refresh():
    client = app().client()
    until = fmt_time(client.refresh().refresh_expires_at)
    err_console().print(f"[green]✓[/] Session renewed; valid until {until}.")


# --- institutions ---


@cli.group(
    invoke_without_command=True,
    short_help="List institutions and choose the default one.",
    help="Institutions where your account has active roles; choose the default "
    "one. Without a subcommand: list them.",
    epilog=examples(
        "polon2 institutions list",
        "polon2 institutions use               # pick from a list",
        "polon2 institutions use 2             # number from the list",
        'polon2 institutions use "Akademia"    # part of the name',
        "polon2 institutions current",
    ),
)
@click.pass_context
def institutions(ctx):
    if ctx.invoked_subcommand is None:
        ctx.invoke(institutions_list)


@institutions.command(
    "list",
    help="List institutions where you have active roles; * marks the default.",
    epilog=examples("polon2 institutions list", "polon2 institutions list -o json"),
)
@click.option("-o", "--output", type=click.Choice(LIST_FORMATS), help="Output format.")
@target_options
def institutions_list(output=None):
    ctx = app()
    client = ctx.client()
    default = client.institution
    rows = [
        {"default": "*" if i.id == default else "", "id": i.id, "name": i.name}
        for i in client.institutions()
    ]
    emit_records(rows, output, ["default", "id", "name"])
    if not rows:
        warn("The account has no active role in any institution.")
    elif not default:
        info("No default institution — choose one with `polon2 institutions use`.")


def _match_institution(choice: str, items: list[Institution]) -> Institution:
    if choice.isdigit() and 1 <= int(choice) <= len(items):
        return items[int(choice) - 1]
    for inst in items:
        if inst.id == choice:
            return inst
    needle = choice.casefold()
    found = [i for i in items if needle in i.name.casefold()]
    if len(found) == 1:
        return found[0]
    listing = "; ".join(f"{n}. {i.name}" for n, i in enumerate(items, 1))
    if found:
        raise CliError(
            f"{choice!r} matches {len(found)} institutions.",
            hint=f"Be more specific or give the number: {listing}",
            exit_code=EXIT_USAGE,
        )
    raise CliError(
        f"No institution with an active role matches {choice!r}.",
        hint=f"Choose one of: {listing}",
        exit_code=EXIT_USAGE,
    )


@institutions.command(
    "use",
    help="Set the default institution (stored next to the token). INSTITUTION "
    "is a UUID, a number from `polon2 institutions list` or part of the name; "
    "without it you pick from a list.",
    epilog=examples(
        "polon2 institutions use",
        "polon2 institutions use 2",
        'polon2 institutions use "Akademia"',
        "polon2 institutions use --unset",
    ),
)
@click.argument("institution", required=False)
@click.option("--unset", is_flag=True, help="Remove the default institution.")
@target_options
def institutions_use(institution, unset):
    ctx = app()
    if unset:
        ctx.set_institution(None)
        err_console().print("[green]✓[/] Default institution removed.")
        return
    items = ctx.client().institutions()
    if not items:
        raise CliError("The account has no active role in any institution.")
    if institution:
        chosen = _match_institution(institution, items)
    elif len(items) == 1:
        chosen = items[0]
    elif sys.stdin.isatty():
        current = stored_institution(ctx.token_path)
        chosen_id = choose_institution(items, current)
        chosen = next(i for i in items if i.id == chosen_id)
    else:
        raise CliError(
            "Give the institution (UUID, number or part of the name).",
            hint="polon2 institutions list",
            exit_code=EXIT_USAGE,
        )
    ctx.set_institution(chosen.id)
    err_console().print(f"[green]✓[/] Default institution: {escape(chosen.name)}")


@institutions.command(
    "current",
    help="Show the institution used by commands, with its main institution "
    "(employees-api getMainInstitution).",
    epilog=examples(
        "polon2 institutions current", "polon2 institutions current -o json"
    ),
)
@click.option(
    "-o", "--output", type=click.Choice(["table", "json"]), help="Output format."
)
@target_options
def institutions_current(output):
    ctx = app()
    client = ctx.institution_client()
    names = {i.id: i.name for i in client.institutions()}
    main = client.main_institution()
    data = {
        "id": client.institution,
        "name": names.get(client.institution),
        "activeRole": client.institution in names,
        "main": main,
    }
    if output == "json":
        emit_object(data, "json")
        return
    console = out_console()
    console.print(f"[bold]{escape(data['name'] or '(no active role)')}[/]")
    console.print(f"  id:                {data['id']}")
    if isinstance(main, dict):
        name = escape(str(main.get("mainInstitutionName") or ""))
        console.print(
            f"  main institution:  {name} [dim]{main.get('mainInstitutionId') or ''}[/]"
        )


cli.add_command(people)
cli.add_command(projects)
cli.add_command(patents)
cli.add_command(arts)
cli.add_command(dictionaries)

# --- api ---

MODULES = {
    "employees": "Employees (pracownicy)",
    "projects": "Research projects (projekty naukowe)",
    "patents": "Patents (patenty i prawa ochronne)",
    "arts": "Artistic achievements (osiągnięcia artystyczne)",
    "institutions": "Institutions (instytucje)",
    "users": "Users (użytkownicy)",
    "fields-of-study": "Fields of study (kierunki studiów)",
    "pdat": "PhD candidates (osoby ubiegające się o stopień doktora)",
    "doctoral-studies": "Doctoral schools (szkoły doktorskie)",
    "rppd": "Theses repository (repozytorium prac dyplomowych)",
    "dfi": "Financial data (dane finansowe instytucji)",
}


@cli.group(
    help="Raw read-only requests to any POL-on endpoint (like `gh api`).",
    short_help="Raw GET requests to any endpoint (like `gh api`).",
    no_args_is_help=True,
    epilog=examples(
        "polon2 api modules",
        "polon2 api get employees-api/v1.0/getMainInstitution",
        "polon2 api get --no-institution users-api/currentuser/permissions",
        "polon2 api get employees-api/v2.0/employees/find -p surname=Nowak --paginate",
    ),
)
def api():
    pass


@api.command(
    "get",
    help="GET an API path and print the JSON response. PATH is relative to the "
    "API root (e.g. employees-api/v1.0/getMainInstitution); a full "
    "https://polon2.opi.org.pl/… URL works too.\n\nWARNING: raw responses may "
    "contain PESEL and identity document numbers — add --strip-identity.",
    epilog=examples(
        "polon2 api get employees-api/v1.0/getMainInstitution",
        "polon2 api get --no-institution users-api/currentuser/permissions",
        "polon2 api get projects-api/dicts/projectClassifications -o jsonl",
        "polon2 api get patents-api/patents -p patentType=INVENTION_TYPE --paginate",
        "polon2 api get employees-api/v2.0/employees/find -p size=5 --strip-identity",
    ),
)
@click.argument("path")
@click.option(
    "-p",
    "--param",
    "params",
    multiple=True,
    metavar="KEY=VALUE",
    help="Query parameter (repeatable).",
)
@click.option(
    "--no-institution",
    is_flag=True,
    help="Do not send the institution header (account-level and public endpoints).",
)
@click.option(
    "--strip-identity", is_flag=True, help="Remove PESEL and identity document numbers."
)
@click.option(
    "--paginate",
    is_flag=True,
    help="Fetch every page of a listing and print the records.",
)
@click.option(
    "-L",
    "--limit",
    type=click.IntRange(min=0),
    default=0,
    help="With --paginate: at most this many records (0 = all).",
)
@click.option(
    "-o",
    "--output",
    type=click.Choice(["json", "jsonl"]),
    default="json",
    show_default=True,
    help="jsonl prints one record (or list element) per line.",
)
@target_options
def api_get(path, params, no_institution, strip_identity, paginate, limit, output):
    ctx = app()
    client = ctx.client() if no_institution else ctx.institution_client()
    base = client.environment.api_url
    if path.startswith(("http://", "https://")):
        if not path.startswith(base + "/"):
            raise CliError(
                f"{path} is not a URL of the {ctx.env} API ({base}).",
                exit_code=EXIT_USAGE,
            )
        path = path[len(base) + 1 :]
    query = parse_pairs(params)
    if paginate:
        size = int(query.pop("size", 0) or 0) or (min(limit, 100) if limit else 100)
        query.pop("page", None)

        def records():
            n = 0
            for item in client.iter_items(path, query, page_size=size):
                yield strip_identity_data(item) if strip_identity else item
                n += 1
                if limit and n >= limit:
                    return

        if output == "jsonl":
            emit_records(records(), "jsonl", [])
        else:
            emit_object(list(records()), "json")
        return
    data = client.get(path, query or None, institution=not no_institution)
    if strip_identity:
        data = strip_identity_data(data)
    if output == "jsonl" and isinstance(data, list):
        emit_records(data, "jsonl", [])
    else:
        emit_object(data, "json")


@api.command(
    "modules",
    help="POL-on 2 API modules and the URLs of their OpenAPI specifications.",
    epilog=examples("polon2 api modules", "polon2 --env demo api modules -o json"),
)
@click.option("-o", "--output", type=click.Choice(LIST_FORMATS), help="Output format.")
@target_options
def api_modules(output):
    base = get_environment(app().env).api_url
    rows = [
        {
            "module": f"{m}-api",
            "description": d,
            "openapi": f"{base}/{m}-api/v3/api-docs",
            "swagger": f"{base}/{m}-api/swagger-ui.html",
        }
        for m, d in MODULES.items()
    ]
    emit_records(rows, output, ["module", "description", "openapi"])


# --- completion ---

COMPLETION_HELP = """Print the shell completion script for bash, zsh or fish.

\b
Install:
  bash:  echo 'eval "$(polon2 completion bash)"' >> ~/.bashrc
  zsh:   echo 'eval "$(polon2 completion zsh)"' >> ~/.zshrc
  fish:  polon2 completion fish > ~/.config/fish/completions/polon2.fish
"""


@cli.command(
    "completion",
    help=COMPLETION_HELP,
    short_help="Shell completion script (bash, zsh, fish).",
)
@click.argument("shell", type=click.Choice(["bash", "zsh", "fish"]))
def completion(shell):
    from click.shell_completion import get_completion_class

    cls = get_completion_class(shell)
    click.echo(cls(cli, {}, "polon2", "_POLON2_COMPLETE").source())


# --- 0.1.x commands, kept hidden for a while ---


def _deprecated(old: str, new: str) -> None:
    warn(f"`polon2 {old}` is deprecated and will be removed; use `polon2 {new}`.")


@cli.command("login", hidden=True)
@click.option("--username", "-u")
@click.pass_context
def legacy_login(ctx, username):
    _deprecated("login", "auth login")
    ctx.invoke(auth_login, username=username, password_stdin=False, otp=None)


@cli.command("logout", hidden=True)
@click.pass_context
def legacy_logout(ctx):
    _deprecated("logout", "auth logout")
    ctx.invoke(auth_logout)


@cli.command("get", hidden=True)
@click.argument("path")
@click.option("-p", "--param", "params", multiple=True)
@click.option("--no-institution", is_flag=True)
@click.option("--strip-identity", is_flag=True)
@click.pass_context
def legacy_get(ctx, path, params, no_institution, strip_identity):
    _deprecated("get", "api get")
    ctx.invoke(
        api_get,
        path=path,
        params=params,
        no_institution=no_institution,
        strip_identity=strip_identity,
        paginate=False,
        limit=0,
        output="json",
    )


@cli.command("count", hidden=True)
@click.argument("resource", type=click.Choice(list(RESOURCE_SPECS)))
def legacy_count(resource):
    spec = RESOURCE_SPECS[resource]
    _deprecated(f"count {resource}", f"{spec.name} count")
    click.echo(app().institution_client().count(spec.resource))


def main(argv=None) -> int:
    """Entry point of ``polon2``; returns the exit code."""
    try:
        result = cli.main(
            args=list(sys.argv[1:] if argv is None else argv),
            prog_name="polon2",
            standalone_mode=False,
        )
    except click.ClickException as e:
        e.show()
        if type(e).__name__ == "NoArgsIsHelpError":  # bare `polon2 people`
            return 0
        return e.exit_code
    except click.Abort:
        err_console().print("Aborted.")
        return EXIT_INTERRUPTED
    except PolonError as e:
        error = explain(e, _current["env"])
        error.show()
        return error.exit_code
    except BrokenPipeError:
        # Output piped to e.g. `head`, which closed it early.
        sys.stderr.close()
        return 0
    return result if isinstance(result, int) else 0
