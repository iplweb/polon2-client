"""``people``, ``projects``, ``patents``, ``arts`` and ``dict`` commands.

All of them only read data (HTTP GET).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import click

from ..client import DEFAULT_PAGE_SIZE, PolonClient
from ..identity import strip_identity_data
from ..resources import (
    ARTISTIC_ACHIEVEMENTS,
    EMPLOYEES,
    PATENTS,
    PROJECTS,
    Resource,
)
from ._common import Group, examples, parse_pairs, target_options
from ._output import (
    LIST_FORMATS,
    OBJECT_FORMATS,
    emit_object,
    emit_records,
    info,
    parse_columns,
)
from ._state import app

DEFAULT_LIMIT = 30


def _date(value):
    return value.date().isoformat() if value is not None else None


def _upper(value):
    return value.upper().replace("-", "_") if value is not None else None


def _choice(*values: str) -> click.Choice:
    return click.Choice(values, case_sensitive=False)


@dataclass(frozen=True)
class Filter:
    """A command line option mapped to a query parameter of the API."""

    flag: str
    param: str
    help: str
    type: Any = str
    multiple: bool = False
    convert: Callable[[Any], Any] | None = None
    metavar: str | None = None

    @property
    def dest(self) -> str:
        return "filter_" + self.flag.lstrip("-").replace("-", "_")

    def option(self, f):
        return click.option(
            self.flag,
            self.dest,
            type=self.type,
            multiple=self.multiple,
            metavar=self.metavar,
            help=self.help,
        )(f)

    def value(self, kwargs) -> Any:
        value = kwargs.get(self.dest)
        if value in (None, (), False):
            return None
        if self.convert is not None:
            if self.multiple:
                return [self.convert(v) for v in value]
            return self.convert(value)
        return list(value) if self.multiple else value


DATE = click.DateTime(formats=["%Y-%m-%d"])


@dataclass(frozen=True)
class ResourceSpec:
    """How one POL-on listing is exposed as a command group."""

    name: str
    resource: Resource
    singular: str
    plural: str
    summary: str
    short_help: str
    columns: tuple[str, ...]
    filters: tuple[Filter, ...]
    search_help: str
    search_by: str
    search_params: Callable[[str], dict]
    get: Callable[[PolonClient, str], Any]
    get_help: str
    #: Where to find an ID (shown when it is missing).
    id_hint: str
    #: Records may contain PESEL / identity document numbers.
    identity: bool = False
    adjust_params: Callable[[dict], dict] | None = None
    examples: dict[str, tuple[str, ...]] = field(default_factory=dict)


def _apply(f, decorators):
    """Apply option decorators so that they are listed in the given order."""
    for decorator in reversed(decorators):
        f = decorator(f)
    return f


def filter_options(spec: ResourceSpec):
    def decorator(f):
        raw = click.option(
            "-f",
            "--filter",
            "raw_filters",
            multiple=True,
            metavar="KEY=VALUE",
            help="Any other query parameter of the API endpoint (repeatable).",
        )
        return _apply(f, [flt.option for flt in spec.filters] + [raw])

    return decorator


def build_params(spec: ResourceSpec, kwargs) -> dict:
    params = {}
    for flt in spec.filters:
        value = flt.value(kwargs)
        if value is not None:
            params[flt.param] = value
    params.update(parse_pairs(kwargs.get("raw_filters"), "--filter"))
    if spec.adjust_params is not None:
        params = spec.adjust_params(params)
    return params


def listing_options(default_format: str | None = None, export: bool = False):
    decorators = []
    if not export:
        decorators += [
            click.option(
                "-L",
                "--limit",
                type=click.IntRange(min=0),
                default=DEFAULT_LIMIT,
                show_default=True,
                help="Maximum number of records (0 = no limit).",
            ),
            click.option(
                "--all", "all_", is_flag=True, help="All records (same as --limit 0)."
            ),
        ]
    decorators += [
        click.option(
            "-o",
            "--output",
            type=click.Choice(LIST_FORMATS),
            default=default_format,
            help="Output format [default: table on a terminal, tsv when piped]."
            if default_format is None
            else f"Output format [default: {default_format}].",
        ),
        click.option(
            "-c",
            "--columns",
            metavar="COL,COL",
            help="Columns to show (dotted paths, e.g. surname,birthYear); "
            "with json/jsonl only these fields are written.",
        ),
        click.option(
            "--sort",
            multiple=True,
            metavar="FIELD[,asc|desc]",
            help="Sort order passed to the API (repeatable).",
        ),
        click.option(
            "--page-size",
            type=click.IntRange(1, 1000),
            default=DEFAULT_PAGE_SIZE,
            show_default=True,
            hidden=True,
        ),
    ]
    return lambda f: _apply(f, decorators)


def identity_option(f):
    return click.option(
        "--with-identity",
        is_flag=True,
        help="Keep PESEL and identity document numbers (removed by default).",
    )(f)


def iter_records(
    client: PolonClient,
    spec: ResourceSpec,
    params: dict,
    *,
    limit: int | None,
    page_size: int,
    keep_identity: bool,
    totals: dict,
) -> Iterator[Any]:
    size = min(limit, page_size) if limit else page_size
    n = 0
    for page in client.paginate(spec.resource, params, page_size=size):
        if "total" not in totals:
            totals["total"] = page.total_items
        for item in page.items:
            yield item if keep_identity else strip_identity_data(item)
            n += 1
            if limit is not None and n >= limit:
                return


def run_listing(spec: ResourceSpec, params: dict, kwargs, *, export=False) -> None:
    client = app().institution_client()
    if kwargs.get("sort"):
        params["sort"] = list(kwargs["sort"])
    limit = None
    if not export and not kwargs.get("all_") and kwargs.get("limit"):
        limit = kwargs["limit"]
    columns = parse_columns(kwargs.get("columns"))
    totals: dict = {}
    records = iter_records(
        client,
        spec,
        params,
        limit=limit,
        page_size=kwargs.get("page_size") or DEFAULT_PAGE_SIZE,
        keep_identity=bool(kwargs.get("with_identity")),
        totals=totals,
    )
    target = kwargs.get("file")
    if target:
        with open(target, "w", encoding="utf-8", newline="") as f:
            count = emit_records(
                records,
                kwargs.get("output"),
                columns or list(spec.columns),
                explicit_columns=columns is not None,
                file=f,
            )
        info(f"Wrote {count} {spec.plural} to {target}.")
        return
    count = emit_records(
        records,
        kwargs.get("output"),
        columns or list(spec.columns),
        explicit_columns=columns is not None,
    )
    total = totals.get("total")
    if count == 0:
        info(f"No {spec.plural} found.")
    elif total is not None and count < total:
        info(
            f"Showing {count} of {total} {spec.plural}. "
            "Use --limit N or --all to see more."
        )


def require_id(record_id: str | None, hint: str) -> None:
    if not record_id:
        raise click.UsageError(f"Missing ID: give {hint}.")


def make_group(spec: ResourceSpec) -> Group:
    group = Group(
        spec.name,
        help=spec.summary,
        short_help=spec.short_help,
        no_args_is_help=True,
        epilog=examples(*spec.examples.get("group", ())),
    )

    @group.command(
        "list",
        short_help=f"List {spec.plural} (filters, --limit, --all).",
        help=f"List {spec.plural} of the institution (the first {DEFAULT_LIMIT} "
        "unless --limit/--all). Filters narrow the list.",
        epilog=examples(*spec.examples.get("list", ())),
    )
    @filter_options(spec)
    @listing_options()
    @target_options
    def list_cmd(**kwargs):
        run_listing(spec, build_params(spec, kwargs), kwargs)

    if spec.identity:
        list_cmd = identity_option(list_cmd)

    @group.command(
        "search",
        short_help=f"Find {spec.plural} by {spec.search_by}.",
        help=spec.search_help,
        epilog=examples(*spec.examples.get("search", ())),
    )
    @click.argument("text")
    @filter_options(spec)
    @listing_options()
    @target_options
    def search_cmd(text, **kwargs):
        params = build_params(spec, kwargs)
        params.update(spec.search_params(text))
        run_listing(spec, params, kwargs)

    if spec.identity:
        search_cmd = identity_option(search_cmd)

    @group.command(
        "count",
        short_help=f"Count {spec.plural}.",
        help=f"Print the number of {spec.plural} (with the same filters as `list`).",
        epilog=examples(*spec.examples.get("count", ())),
    )
    @filter_options(spec)
    @target_options
    def count_cmd(**kwargs):
        client = app().institution_client()
        click.echo(client.count(spec.resource, build_params(spec, kwargs)))

    @group.command(
        "export",
        short_help=f"Export all {spec.plural} (JSONL, CSV, …).",
        help=f"Write all {spec.plural} (every page) as JSON Lines, CSV or "
        "another format — to a file or to stdout.",
        epilog=examples(*spec.examples.get("export", ())),
    )
    @filter_options(spec)
    @listing_options(default_format="jsonl", export=True)
    @click.option(
        "--file",
        type=click.Path(dir_okay=False, writable=True),
        help="Write to this file instead of stdout.",
    )
    @target_options
    def export_cmd(**kwargs):
        run_listing(spec, build_params(spec, kwargs), kwargs, export=True)

    if spec.identity:
        export_cmd = identity_option(export_cmd)

    @group.command(
        "get",
        short_help=f"Show one {spec.singular} in detail.",
        help=spec.get_help,
        epilog=examples(*spec.examples.get("get", ())),
    )
    @click.argument("record_id", metavar="ID", required=False)
    @click.option(
        "-o",
        "--output",
        type=click.Choice(OBJECT_FORMATS),
        help="json (default) or table (one row per field).",
    )
    @target_options
    def get_cmd(record_id, output, with_identity=False):
        require_id(record_id, spec.id_hint)
        client = app().institution_client()
        data = spec.get(client, record_id)
        emit_object(data if with_identity else strip_identity_data(data), output)

    if spec.identity:
        identity_option(get_cmd)

    return group


def detail_command(
    group: Group,
    name: str,
    *,
    help: str,
    short_help: str,
    fetch: Callable[..., Any],
    rows: Callable[[Any], Iterator[dict]],
    columns: tuple[str, ...],
    noun: str,
    id_hint: str,
    flags: tuple[tuple[str, str], ...] = (),
    example: tuple[str, ...] = (),
    identity: bool = False,
):
    """A command ``<group> <name> ID`` showing rows derived from one API
    response. ``-o json`` prints the response as is."""

    def callback(record_id, output, columns_, with_identity=False, **flag_values):
        require_id(record_id, id_hint)
        client = app().institution_client()
        data = fetch(client, record_id, **flag_values)
        if not with_identity:
            data = strip_identity_data(data)
        if output == "json":
            emit_object(data, "json")
            return
        chosen = parse_columns(columns_)
        count = emit_records(
            rows(data),
            output,
            chosen or list(columns),
            explicit_columns=chosen is not None,
        )
        if count == 0:
            info(f"No {noun}.")

    params = [
        click.Argument(["record_id"], metavar="ID", required=False),
        click.Option(
            ["-o", "--output"],
            type=click.Choice(LIST_FORMATS),
            help="Output format; json prints the API response as is "
            "[default: table on a terminal, tsv when piped].",
        ),
        click.Option(
            ["-c", "--columns", "columns_"],
            metavar="COL,COL",
            help="Columns to show.",
        ),
    ]
    for flag, flag_help in flags:
        params.append(click.Option([flag], is_flag=True, help=flag_help))
    if identity:
        params.append(
            click.Option(
                ["--with-identity"],
                is_flag=True,
                help="Keep PESEL and identity document numbers (removed by default).",
            )
        )
    command = click.Command(
        name,
        callback=callback,
        params=params,
        help=help,
        short_help=short_help,
        epilog=examples(*example),
        context_settings=group.context_settings,
    )
    target_options(command.callback)
    # target_options decorates a function; attach its options to the command.
    command.params.extend(command.callback.__click_params__[::-1])
    group.add_command(command)
    return command


# --- people ---


def _people_search(text: str) -> dict:
    words = text.split()
    if len(words) >= 2:
        return {"name": words[0], "surname": " ".join(words[1:])}
    return {"surname": text}


def _people_adjust(params: dict) -> dict:
    if "employmentPeriod" not in params and (
        "employmentFrom" in params or "employmentTo" in params
    ):
        params["employmentPeriod"] = "EMPLOYMENT_PERIOD"
    return params


PERIODS = {
    "current": "CURRENT_EMPLOYMENT",
    "range": "EMPLOYMENT_PERIOD",
    "on-day": "EMPLOYMENT_ON_DAY",
    "penalty": "PENALTY",
}

PEOPLE = ResourceSpec(
    name="people",
    id_hint="an employeeId — find it with "
    "`polon2 people search SURNAME` or `polon2 people list`",
    search_by="name",
    short_help="Employees: list, search, details, employments, degrees, disciplines.",
    resource=EMPLOYEES,
    singular="employee",
    plural="employees",
    summary="Employees of the institution (employees-api): list, search, details, "
    "employments, degrees and titles, discipline statements.\n\n"
    "Identifiers: ID is the `employeeId` shown by `polon2 people list`. PESEL "
    "and identity document numbers are removed from the output unless you "
    "pass --with-identity.",
    columns=(
        "employeeId",
        "surname",
        "name",
        "secondName",
        "birthYear",
        "employeeType",
    ),
    filters=(
        Filter("--surname", "surname", "Surname."),
        Filter("--name", "name", "First name."),
        Filter(
            "--period",
            "employmentPeriod",
            "Employment: current (API default), range (with --from/--to), "
            "on-day (with --from), penalty.",
            type=_choice(*PERIODS),
            convert=lambda v: PERIODS[v.lower()],
        ),
        Filter(
            "--from",
            "employmentFrom",
            "Employed on or after this day (YYYY-MM-DD); implies --period range.",
            type=DATE,
            convert=_date,
            metavar="DATE",
        ),
        Filter(
            "--to",
            "employmentTo",
            "Employed on or before this day (YYYY-MM-DD).",
            type=DATE,
            convert=_date,
            metavar="DATE",
        ),
        Filter(
            "--work-character",
            "workCharacter",
            "Character of work (e.g. PN = research, PBT = research and "
            "teaching, PNNA = non-teaching).",
            type=_choice("NA", "PNT", "PN", "PBT", "PBIBL", "PNNA", "INNI", "PB"),
            convert=str.upper,
        ),
        Filter(
            "--other",
            "otherFilters",
            "Extra filter (repeatable): historical-data, ended-30-days, "
            "managerial-function, has-n-statement, …",
            type=_choice(
                "historical-data",
                "ended-30-days",
                "managerial-function",
                "only-simple-conditions",
                "without-conditions",
                "simple-conditions-not-fits",
                "has-penalty",
                "has-n-statement",
            ),
            multiple=True,
            convert=_upper,
            metavar="FILTER",
        ),
    ),
    search_help="Find employees by name: one word is a surname, more words are "
    "`FIRST-NAME SURNAME`.",
    search_params=_people_search,
    get=lambda client, i: client.employee(i),
    get_help="Show an employee's details: personal data, ORCID, degree "
    "(employees-api v2.1 details).",
    identity=True,
    adjust_params=_people_adjust,
    examples={
        "group": (
            "polon2 people list",
            "polon2 people search Kowalski",
            "polon2 people disciplines EMPLOYEE_ID",
        ),
        "list": (
            "polon2 people list --limit 10",
            "polon2 people list --all -o csv > people.csv",
            "polon2 people list --from 2022-01-01 --to 2025-12-31 --all",
            "polon2 people list --other managerial-function -c surname,name",
            "polon2 people list --sort surname,asc -o json",
        ),
        "search": (
            "polon2 people search Kowalski",
            'polon2 people search "Jan Kowalski"',
        ),
        "count": ("polon2 people count", "polon2 people count --from 2022-01-01"),
        "export": (
            "polon2 people export --file people.jsonl",
            "polon2 people export -o csv --file people.csv",
        ),
        "get": (
            "polon2 people get EMPLOYEE_ID",
            "polon2 people get EMPLOYEE_ID -o table",
        ),
    },
)


def _label(value) -> str | None:
    if isinstance(value, dict):
        return value.get("label") or value.get("name") or value.get("code")
    return value


def _code(value) -> str | None:
    return value.get("code") if isinstance(value, dict) else None


def employment_rows(data) -> Iterator[dict]:
    if isinstance(data, list):
        yield from (r for r in data if isinstance(r, dict))
        return
    if isinstance(data, dict):
        for key, value in data.items():
            if key.startswith("_"):
                continue
            if isinstance(value, list):
                yield from (r for r in value if isinstance(r, dict))
            elif isinstance(value, dict):
                yield value


def degree_rows(data) -> Iterator[dict]:
    if not isinstance(data, dict):
        return
    groups = []
    if isinstance(data.get("myInstitutionDegreesAndTitles"), dict):
        groups.append(data["myInstitutionDegreesAndTitles"])
    groups.extend(
        g
        for g in data.get("otherInstitutionsDegreesAndTitles") or []
        if isinstance(g, dict)
    )
    for g in groups:
        institution = _label(g.get("institution"))
        for t in g.get("professionalTitles") or []:
            yield {
                "institution": institution,
                "kind": "professional title",
                "name": t.get("titleKind") or t.get("foreignTitleLabel"),
                "year": t.get("titleReceivedYear"),
                "field": t.get("fieldOfStudy"),
                "grantedBy": t.get("grantingInstitutionName")
                or t.get("grantingHistoricalInstitutionName")
                or t.get("grantingForeignInstitutionName"),
            }
        for d in g.get("academicDegrees") or []:
            yield {
                "institution": institution,
                "kind": "academic degree",
                "name": d.get("academicDegree"),
                "year": d.get("degreeAcceptanceYear"),
                "field": _label(d.get("discipline"))
                or d.get("disciplineCustom")
                or _label(d.get("domain"))
                or d.get("domainCustom"),
                "grantedBy": _label(d.get("grantingPolishInstitution"))
                or d.get("grantingPolishHistoricalInstitutionName")
                or d.get("grantingForeignInstitutionName")
                or _label(d.get("autoValidatedForeignInstitution")),
            }
        for d in g.get("equivalentDegrees") or []:
            yield {
                "institution": institution,
                "kind": "equivalent degree",
                "name": d.get("academicDegree"),
                "year": d.get("academicDegreeAcceptanceYear"),
                "field": _label(d.get("discipline")),
                "grantedBy": None,
            }
        for t in g.get("academicTitles") or []:
            disciplines = t.get("disciplines") or []
            yield {
                "institution": institution,
                "kind": "academic title",
                "name": t.get("academicTitle"),
                "year": t.get("titleAcceptanceYear") or t.get("year"),
                "field": ", ".join(filter(None, (_label(x) for x in disciplines)))
                or _label(t.get("domain")),
                "grantedBy": None,
            }


def _shares(participations) -> str:
    parts = []
    for p in sorted(
        (p for p in participations or [] if isinstance(p, dict)),
        key=lambda p: p.get("fromDate") or "",
    ):
        share = f"{p.get('discipline1Percentage')}%"
        if p.get("discipline2Percentage") is not None:
            share += f" / {p.get('discipline2Percentage')}%"
        parts.append(f"{share} from {p['fromDate']}" if p.get("fromDate") else share)
    return "; ".join(parts)


def discipline_rows(data) -> Iterator[dict]:
    if not isinstance(data, dict):
        return
    groups = []
    if isinstance(data.get("myInstDisciplineStatement"), dict):
        groups.append(data["myInstDisciplineStatement"])
    groups.extend(
        g
        for g in data.get("otherInstDisciplineStatements") or []
        if isinstance(g, dict)
    )
    for g in groups:
        for s in g.get("disciplineStatements") or []:
            d1 = (s.get("discipline1") or {}).get("discipline")
            d2 = (s.get("discipline2") or {}).get("discipline")
            period = s.get("employmentPeriod") or {}
            yield {
                "institution": g.get("institutionName"),
                "institutionId": g.get("institutionId"),
                "statementFrom": s.get("statementFrom"),
                "discipline1": _label(d1),
                "discipline1Code": _code(d1),
                "discipline2": _label(d2),
                "discipline2Code": _code(d2),
                "shares": _shares(s.get("participations")),
                "employmentFrom": period.get("employmentFrom"),
                "employmentTo": period.get("employmentTo"),
                "statementId": s.get("disciplineStatementId"),
            }


def function_rows(data) -> Iterator[dict]:
    if not isinstance(data, dict):
        return
    groups = []
    if isinstance(data.get("myInstManagerialFunctions"), dict):
        groups.append(data["myInstManagerialFunctions"])
    groups.extend(
        g for g in data.get("managerialFunctions") or [] if isinstance(g, dict)
    )
    seen = set()
    for g in groups:
        for f in g.get("functions") or []:
            key = f.get("id") or id(f)
            if key in seen:
                continue
            seen.add(key)
            yield {
                "institution": _label(g.get("institution")),
                "function": f.get("function"),
                "scope": f.get("functionScope"),
                "from": f.get("functionStartDate"),
                "to": f.get("functionEndDate"),
            }


def _employments(client, record_id, all_institutions=False, archive=False):
    if archive:
        return client.archive_employments(record_id)
    return client.employments(record_id, all_institutions=all_institutions)


people = make_group(PEOPLE)
people.aliases = {"ls": "list", "find": "search", "show": "get"}

detail_command(
    people,
    "employments",
    short_help="Employments of an employee.",
    help="Employments of an employee: in this institution (default), in all "
    "institutions, or past ones.",
    fetch=_employments,
    rows=employment_rows,
    columns=("institutionName", "fromDate", "toDate", "employmentId"),
    noun="employments",
    id_hint=PEOPLE.id_hint,
    flags=(
        ("--all-institutions", "Current employments in every institution."),
        ("--archive", "Past employments in every institution."),
    ),
    example=(
        "polon2 people employments EMPLOYEE_ID",
        "polon2 people employments EMPLOYEE_ID --all-institutions",
        "polon2 people employments EMPLOYEE_ID --archive -o json",
    ),
)
detail_command(
    people,
    "degrees",
    short_help="Titles and degrees of an employee.",
    help="Professional titles, academic degrees and titles of an employee "
    "(from POL-on 1 and 2, all institutions).",
    fetch=lambda client, i: client.degrees_and_titles(i),
    rows=degree_rows,
    columns=("kind", "name", "year", "field", "grantedBy", "institution"),
    noun="degrees or titles",
    id_hint=PEOPLE.id_hint,
    example=(
        "polon2 people degrees EMPLOYEE_ID",
        "polon2 people degrees EMPLOYEE_ID -o json",
    ),
)
detail_command(
    people,
    "disciplines",
    short_help="Discipline statements of an employee.",
    help="Discipline statements of an employee: disciplines, their share of "
    "working time, since when (current, or --archive).",
    fetch=lambda client, i, archive=False: client.discipline_statements(
        i, archive=archive
    ),
    rows=discipline_rows,
    columns=(
        "institution",
        "statementFrom",
        "discipline1",
        "discipline2",
        "shares",
        "employmentFrom",
        "employmentTo",
    ),
    noun="discipline statements",
    id_hint=PEOPLE.id_hint,
    flags=(("--archive", "Archived statements instead of current ones."),),
    example=(
        "polon2 people disciplines EMPLOYEE_ID",
        "polon2 people disciplines EMPLOYEE_ID --archive",
        "polon2 people disciplines EMPLOYEE_ID -c discipline1Code,shares -o csv",
    ),
)
detail_command(
    people,
    "functions",
    short_help="Managerial functions of an employee.",
    help="Managerial functions of an employee (current, or --archive).",
    fetch=lambda client, i, archive=False: client.managerial_functions(
        i, archive=archive
    ),
    rows=function_rows,
    columns=("institution", "function", "scope", "from", "to"),
    noun="managerial functions",
    id_hint=PEOPLE.id_hint,
    flags=(("--archive", "Archived functions instead of current ones."),),
    example=("polon2 people functions EMPLOYEE_ID",),
)

# --- projects ---

PROJECTS_SPEC = ResourceSpec(
    name="projects",
    id_hint="a project id — find it with "
    "`polon2 projects search TITLE` or `polon2 projects list`",
    search_by="title",
    short_help="Research projects: list, search, count, export, details.",
    resource=PROJECTS,
    singular="project",
    plural="projects",
    summary="Research projects of the institution (projects-api).\n\n"
    "Identifiers: ID is the `id` shown by `polon2 projects list`.",
    columns=(
        "id",
        "projectNumber",
        "projectTitle",
        "projectClassification",
        "implementationDate",
        "projectManager",
    ),
    filters=(
        Filter("--title", "projectTitle", "Title (or part of it)."),
        Filter("--number", "projectNumber", "Project number."),
        Filter("--manager-surname", "surnameOfTheProjectManager", "Manager's surname."),
        Filter(
            "--classification",
            "projectClassification",
            "Competition / programme code (dictionary: "
            "`polon2 api get projects-api/dicts/projectClassifications`).",
        ),
        Filter("--discipline", "discipline", "Discipline code."),
        Filter(
            "--from",
            "implementationDateFrom",
            "Implemented on or after (YYYY-MM-DD).",
            type=DATE,
            convert=_date,
            metavar="DATE",
        ),
        Filter(
            "--to",
            "implementationDateTo",
            "Implemented on or before (YYYY-MM-DD).",
            type=DATE,
            convert=_date,
            metavar="DATE",
        ),
    ),
    search_help="Find projects by title.",
    search_params=lambda text: {"projectTitle": text},
    get=lambda client, i: client.project(i),
    get_help="Show a project: basic information, financing and implementing "
    "institutions, managers, funds.",
    examples={
        "group": ("polon2 projects list", "polon2 projects get PROJECT_ID"),
        "list": (
            "polon2 projects list --limit 5",
            "polon2 projects list --from 2023-01-01 --all -o csv",
        ),
        "search": ("polon2 projects search grafen",),
        "count": ("polon2 projects count",),
        "export": ("polon2 projects export --file projects.jsonl",),
        "get": (
            "polon2 projects get PROJECT_ID",
            "polon2 projects get PROJECT_ID -o table",
        ),
    },
)
projects = make_group(PROJECTS_SPEC)

# --- patents ---

PATENT_TYPE_CHOICES = {
    "invention": "INVENTION_TYPE",
    "utility-model": "UTILITY_MODEL_TYPE",
    "plant": "PLANT_TYPE",
}

PATENTS_SPEC = ResourceSpec(
    name="patents",
    id_hint="a patent id — find it with "
    "`polon2 patents search TITLE` or `polon2 patents list`",
    search_by="title",
    short_help="Patents and utility models: list, search, details, creators.",
    resource=PATENTS,
    singular="patent",
    plural="patents",
    summary="Patents, utility models and plant breeders' rights of the "
    "institution (patents-api).\n\nIdentifiers: ID is the `id` shown by "
    "`polon2 patents list`.",
    columns=(
        "id",
        "patentType",
        "publicationNumber",
        "publicationDate",
        "productTitle",
        "grantingInstitutionName",
    ),
    filters=(
        Filter("--title", "productTitle", "Title of the invention / product."),
        Filter("--number", "publicationNumber", "Publication number."),
        Filter(
            "--type",
            "patentType",
            "Kind of protection.",
            type=_choice(*PATENT_TYPE_CHOICES),
            convert=lambda v: PATENT_TYPE_CHOICES[v.lower()],
        ),
        Filter(
            "--from",
            "publicationDateFrom",
            "Published on or after (YYYY-MM-DD).",
            type=DATE,
            convert=_date,
            metavar="DATE",
        ),
        Filter(
            "--to",
            "publicationDateTo",
            "Published on or before (YYYY-MM-DD).",
            type=DATE,
            convert=_date,
            metavar="DATE",
        ),
    ),
    search_help="Find patents by the title of the invention / product.",
    search_params=lambda text: {"productTitle": text},
    get=lambda client, i: client.patent(i),
    get_help="Show a patent, utility model or plant breeder's right (the kind "
    "is detected automatically).",
    identity=True,
    examples={
        "group": ("polon2 patents list", "polon2 patents statements PATENT_ID"),
        "list": (
            "polon2 patents list --type invention",
            "polon2 patents list --all -o csv",
        ),
        "search": ("polon2 patents search beton",),
        "count": ("polon2 patents count --type utility-model",),
        "export": ("polon2 patents export --file patents.jsonl",),
        "get": ("polon2 patents get PATENT_ID",),
    },
)
patents = make_group(PATENTS_SPEC)


def statement_rows(data) -> Iterator[dict]:
    for s in data if isinstance(data, list) else []:
        if not isinstance(s, dict):
            continue
        yield {
            **s,
            "person": "employee" if s.get("employeeId") else "doctoral candidate",
            "personId": s.get("employeeId") or s.get("phdStudentId"),
        }


detail_command(
    patents,
    "statements",
    short_help="Creators of a patent and their disciplines.",
    help="Creators of a patent who are employees or doctoral candidates, with "
    "the discipline they assigned it to.",
    fetch=lambda client, i: client.patent_statements(i),
    rows=statement_rows,
    columns=(
        "person",
        "lastName",
        "firstName",
        "disciplineLabel",
        "disciplineCode",
        "statementDate",
        "personId",
    ),
    noun="statements",
    id_hint=PATENTS_SPEC.id_hint,
    identity=True,
    example=("polon2 patents statements PATENT_ID",),
)

# --- arts ---

ARTS_SPEC = ResourceSpec(
    name="arts",
    id_hint="an achievementId — find it with "
    "`polon2 arts search TITLE` or `polon2 arts list`",
    search_by="title",
    short_help="Artistic achievements: list, search, count, export, details.",
    resource=ARTISTIC_ACHIEVEMENTS,
    singular="artistic achievement",
    plural="artistic achievements",
    summary="Artistic achievements of the institution (arts-api).\n\n"
    "Identifiers: ID is the `achievementId` shown by `polon2 arts list`.",
    columns=(
        "achievementId",
        "title",
        "achievementKind",
        "discipline",
        "status",
        "authors",
    ),
    filters=(
        Filter("--title", "title", "Title."),
        Filter("--discipline", "discipline", "Discipline code."),
        Filter("--kind", "achievementKind", "Kind of achievement (code)."),
        Filter("--author-surname", "lastName", "Author's surname."),
        Filter("--author-name", "firstName", "Author's first name."),
        Filter(
            "--author-type", "authorType", "EMPLOYEE or PHD_STUDENT.", convert=_upper
        ),
        Filter("--year", "achievementYear", "Year of the achievement.", type=int),
        Filter(
            "--status",
            "status",
            "Validation status.",
            type=_choice("validating", "correct", "has-errors"),
            convert=_upper,
        ),
    ),
    search_help="Find artistic achievements by title.",
    search_params=lambda text: {"title": text},
    get=lambda client, i: client.artistic_achievement(i),
    get_help="Show an artistic achievement (arts-api v1.1).",
    identity=True,
    examples={
        "group": ("polon2 arts list", "polon2 arts count --year 2024"),
        "list": (
            "polon2 arts list --year 2024",
            "polon2 arts list --author-surname Nowak",
        ),
        "search": ("polon2 arts search koncert",),
        "count": ("polon2 arts count",),
        "export": ("polon2 arts export -o csv --file arts.csv",),
        "get": ("polon2 arts get ACHIEVEMENT_ID",),
    },
)
arts = make_group(ARTS_SPEC)

# --- dictionaries ---

dictionaries = Group(
    "dict",
    help="Dictionaries (code lists) used by POL-on.",
    short_help="Dictionaries: scientific disciplines.",
    no_args_is_help=True,
    epilog=examples(
        "polon2 dict disciplines", "polon2 dict disciplines --search inform"
    ),
)

CLASSIFICATIONS = {"new": "NEW", "cksst": "CKSST", "historical": "HISTORICAL"}


@dictionaries.command(
    "disciplines",
    help="Scientific disciplines with their codes and domains.",
    epilog=examples(
        "polon2 dict disciplines",
        "polon2 dict disciplines --classification new -o csv",
        "polon2 dict disciplines --search medic",
    ),
)
@click.option(
    "--classification",
    type=_choice(*CLASSIFICATIONS),
    help="new (2018), cksst (2011), historical.",
)
@click.option("--search", metavar="TEXT", help="Only codes or names containing TEXT.")
@click.option("-o", "--output", type=click.Choice(LIST_FORMATS), help="Output format.")
@click.option("-c", "--columns", metavar="COL,COL", help="Columns to show.")
@target_options
def disciplines_cmd(classification, search, output, columns):
    client = app().client()
    data = client.disciplines(CLASSIFICATIONS.get((classification or "").lower()))
    if search:
        needle = search.casefold()
        data = [
            d
            for d in data
            if needle in str(d.get("code", "")).casefold()
            or needle in str(d.get("label", "")).casefold()
        ]
    chosen = parse_columns(columns)
    count = emit_records(
        data,
        output,
        chosen
        or ["code", "label", "domain.label", "domain.classificationType", "from", "to"],
        explicit_columns=chosen is not None,
    )
    if count == 0:
        info("No disciplines found.")


RESOURCE_SPECS = {
    "employees": PEOPLE,
    "projects": PROJECTS_SPEC,
    "patents": PATENTS_SPEC,
    "artistic-achievements": ARTS_SPEC,
}
