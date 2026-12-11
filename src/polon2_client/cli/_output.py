"""Output formats: table, tsv, csv, json, jsonl."""

from __future__ import annotations

import csv
import json
import sys
from collections.abc import Iterable, Iterator
from typing import Any

import click
from rich import box
from rich.console import Console
from rich.json import JSON
from rich.markup import escape
from rich.table import Table

#: Formats of record listings. ``table`` is the default on a terminal,
#: ``tsv`` (no header, tab-separated) when the output is piped.
LIST_FORMATS = ("table", "tsv", "csv", "json", "jsonl")
#: Formats of a single object.
OBJECT_FORMATS = ("json", "table")


def out_console() -> Console:
    return Console(highlight=False, soft_wrap=not stdout_is_tty())


def err_console() -> Console:
    return Console(stderr=True, highlight=False, soft_wrap=not sys.stderr.isatty())


def stdout_is_tty() -> bool:
    return sys.stdout.isatty()


def info(message: str) -> None:
    """A note for a human on stderr (never mixed with the data on stdout)."""
    err_console().print(f"[dim]{escape(message)}[/]")


def warn(message: str) -> None:
    err_console().print(f"[yellow]warning:[/] {escape(message)}")


def get_value(record: Any, path: str) -> Any:
    """Value at a dotted ``path`` (``discipline1.discipline.label``).

    A list on the way maps the rest of the path over its elements.
    """
    current = record
    parts = path.split(".")
    for i, part in enumerate(parts):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list):
            rest = ".".join(parts[i:])
            return [get_value(x, rest) for x in current]
        else:
            return None
    return current


def cell(value: Any) -> str:
    """Short text of a value for a table / CSV cell."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict):
        if value.get("label"):
            return str(value["label"])
        if value.get("surname"):
            return " ".join(str(value[k]) for k in ("name", "surname") if value.get(k))
        for key in ("name", "title", "code"):
            if value.get(key):
                return str(value[key])
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return ", ".join(c for c in (cell(x) for x in value) if c)
    return str(value)


def parse_columns(text: str | None) -> list[str] | None:
    if not text:
        return None
    columns = [c.strip() for c in text.split(",") if c.strip()]
    if not columns:
        raise click.BadParameter("give at least one column", param_hint="--columns")
    return columns


def _project(record: Any, columns: list[str]) -> dict:
    return {c: get_value(record, c) for c in columns}


def _table_columns(records: list, columns: list[str], explicit: bool) -> list[str]:
    """Default columns without the ones empty in every record; if none is
    left, the scalar keys of the first record."""
    if explicit or not records:
        return columns
    present = [
        c
        for c in columns
        if any(get_value(r, c) not in (None, "", []) for r in records)
    ]
    if present:
        return present
    first = records[0] if isinstance(records[0], dict) else {}
    return [k for k, v in first.items() if not isinstance(v, dict | list)][:8]


def emit_records(
    records: Iterable[Any],
    fmt: str | None,
    columns: list[str],
    *,
    explicit_columns: bool = False,
    file=None,
) -> int:
    """Write records in ``fmt``; return how many were written.

    ``json``/``jsonl`` write whole records unless columns were chosen
    explicitly; the other formats write ``columns``.
    """
    fmt = fmt or ("table" if stdout_is_tty() else "tsv")
    out = file or sys.stdout
    count = 0
    if fmt == "jsonl":
        for r in records:
            data = _project(r, columns) if explicit_columns else r
            out.write(json.dumps(data, ensure_ascii=False) + "\n")
            count += 1
        return count
    if fmt in ("csv", "tsv"):
        writer = csv.writer(
            out,
            delimiter="," if fmt == "csv" else "\t",
            lineterminator="\n",
            quoting=csv.QUOTE_MINIMAL,
        )
        if fmt == "csv":
            writer.writerow(columns)
        for r in records:
            row = [cell(get_value(r, c)) for c in columns]
            if fmt == "tsv":
                row = [v.replace("\t", " ").replace("\n", " ") for v in row]
            writer.writerow(row)
            count += 1
        return count
    items = list(records)
    if fmt == "json":
        data = [_project(r, columns) for r in items] if explicit_columns else items
        _write_json(data, out)
        return len(items)
    if fmt != "table":
        raise click.BadParameter(f"unknown format {fmt!r}", param_hint="--output")
    shown = _table_columns(items, columns, explicit_columns)
    table = Table(box=box.SIMPLE_HEAD, header_style="bold cyan", pad_edge=False)
    for c in shown:
        table.add_column(
            c.rsplit(".", 1)[-1] if not explicit_columns else c, overflow="fold"
        )
    for r in items:
        table.add_row(*(escape(cell(get_value(r, c))) for c in shown))
    console = out_console() if file is None else Console(file=file, highlight=False)
    if items:
        console.print(table)
    return len(items)


def _write_json(data: Any, out) -> None:
    if out is sys.stdout and stdout_is_tty():
        out_console().print(JSON(json.dumps(data, ensure_ascii=False, indent=2)))
    else:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.write("\n")


def flatten(data: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """``(dotted key, scalar)`` pairs of a nested structure (lists indexed)."""
    if isinstance(data, dict):
        if not data and prefix:
            yield prefix, None
        for k, v in data.items():
            if k in ("_links", "links"):
                continue
            yield from flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(data, list):
        if not data and prefix:
            yield prefix, None
        for i, v in enumerate(data):
            yield from flatten(v, f"{prefix}[{i}]")
    else:
        yield prefix, data


def emit_object(data: Any, fmt: str | None) -> None:
    """Write one object: pretty JSON (default) or a two-column table of
    flattened fields."""
    if fmt in (None, "json"):
        _write_json(data, sys.stdout)
        return
    if fmt != "table":
        raise click.BadParameter(f"unknown format {fmt!r}", param_hint="--output")
    table = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    table.add_column("field", style="bold cyan", overflow="fold")
    table.add_column("value", overflow="fold")
    for key, value in flatten(data):
        table.add_row(escape(key), escape(cell(value)))
    out_console().print(table)
