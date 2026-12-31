"""The Pandoc Markdown reader and authored source positions."""

from __future__ import annotations

import bisect
import functools
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from flowmark.lint_dependencies import record_path
from flowmark.pandoc_dialect import PANDOC_FORMAT
from flowmark.reading_cache import kept_reading

PandocJson = str | int | float | bool | None | list["PandocJson"] | dict[str, "PandocJson"]


class PandocUnavailableError(RuntimeError):
    """The required source-position Pandoc binary is unavailable."""


class PandocParseError(ValueError):
    """Pandoc rejected the Markdown input."""


class PandocResourceError(PandocParseError):
    """The reader could not complete within Flowmark's resource limits."""


PANDOC_PARSE_TIMEOUT_SECONDS = 10
PANDOC_HEAP_LIMIT_MIB = 512
PANDOC_PARSE_SECONDS_PER_MILLION_CHARACTERS = 60
PANDOC_HEAP_MIB_PER_MILLION_CHARACTERS = 512
"""
Pandoc reads ordinary Markdown in time and memory proportional to its length, and the
limits exist for the inputs that it does not (jgm/pandoc#1735). So they grow with the
text: one fixed limit is too much for a crafted page and too little for a book.
"""


def run_pandoc_reader(
    pandoc_exe: str, reader_format: str, source: str, *, timeout_seconds: float | None = None, heap_limit_mib: int | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the exact Markdown reader with independent time and GHC heap limits.

    Without a given limit, each one is that of a text of this length.

    The heap bound is not a bound on total process RSS. Invoke the native
    Pandoc executable directly, without moving it out of the caller's process
    group: an editor cancelling Flowmark must also reach its Pandoc child.
    subprocess.run kills and waits for that child on timeout.
    """
    millions = len(source) / 1_000_000
    if timeout_seconds is None:
        timeout_seconds = PANDOC_PARSE_TIMEOUT_SECONDS + PANDOC_PARSE_SECONDS_PER_MILLION_CHARACTERS * millions
    if heap_limit_mib is None:
        heap_limit_mib = PANDOC_HEAP_LIMIT_MIB + round(PANDOC_HEAP_MIB_PER_MILLION_CHARACTERS * millions)
    command = [pandoc_exe, "+RTS", f"-M{heap_limit_mib}M", "-RTS", "-f", reader_format, "-t", "json"]
    try:
        result = subprocess.run(
            command,
            input=source,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as error:
        raise PandocResourceError(f"Pandoc Markdown reader exceeded its {timeout_seconds:.0f} second time limit; no complete parse is available.") from error
    if result.returncode == 251 and "heap exhausted" in result.stderr.casefold():
        raise PandocResourceError(f"Pandoc Markdown reader exceeded its {heap_limit_mib} MiB heap limit; no complete parse is available.")
    if result.returncode != 0 and not result.stderr.strip():
        result.stderr = f"Pandoc Markdown reader exited with status {result.returncode} without a complete parse."
    return result


@dataclass(frozen=True)
class SourcePoint:
    line: int
    column: int


@dataclass(frozen=True)
class SourceRange:
    start: SourcePoint
    end: SourcePoint


@dataclass(frozen=True)
class LocatedNode:
    source_range: SourceRange
    node: dict[str, PandocJson]
    ancestors: tuple[str, ...]


def pandoc_executable() -> str:
    name = os.environ.get("FLOWMARK_PANDOC", "pandoc-flowmark")
    executable = shutil.which(name)
    if executable is None:
        raise PandocUnavailableError(f"Flowmark requires the source-position Pandoc reader `{name}`.")
    record_path(Path(executable))
    return executable


@kept_reading
def reader_json(pandoc_exe: str, reader_format: str, source: str) -> str:
    """
    Pandoc's JSON reading of `source`. Formatting passes that change nothing leave
    the text as it was, so the next pass reuses this reading.
    """
    result = run_pandoc_reader(pandoc_exe, reader_format, source)
    if result.returncode:
        raise PandocParseError(result.stderr.strip())
    return result.stdout


def read_source_ast(source: str, pandoc_exe: str) -> PandocJson:
    """
    Parse with the configured Pandoc dialect and its position extension, with every
    range settled by `_settle_ranges`.

    Each call returns a new tree, so a caller may change it.
    """
    ast = cast(
        PandocJson,
        json.loads(reader_json(pandoc_exe, PANDOC_FORMAT + "+sourcepos", source)),
    )
    _settle_ranges(ast, source.split("\n"))
    return ast


@kept_reading
def located_source_nodes(source: str, pandoc_exe: str) -> tuple[LocatedNode, ...]:
    """
    `located_nodes` of `read_source_ast(source, pandoc_exe)`, read once for each
    text: a pass that changes nothing leaves the text as it was, so the next pass
    reuses this reading. Every caller shares the nodes, so they must not be changed.

    These are the nodes of the body. The reader counts the positions inside a metadata
    value from the start of that value, so they are no places in `source`.
    """
    document = cast(dict[str, PandocJson], json.loads(reader_json(pandoc_exe, PANDOC_FORMAT + "+sourcepos", source)))
    return tuple(located_nodes(document["blocks"], source.split("\n")))


def _settle_ranges(value: PandocJson, lines: list[str]) -> None:
    """
    Rewrite each range in one walk of the tree:

    - Columns become character columns, so a column minus one is an offset into its
      line. Pandoc expands tabs and discards carriage returns. A nonempty range
      starts after any discarded carriage returns at its opening boundary and
      ends before any at its closing boundary.
    - A range that runs past the end of the text ends at the end of the text.
    - A block range that ends at the end of a line's text ends at the start of the
      next line, as Pandoc writes every block that ends before a line break it has
      read, so a block's end line is always the line after its last.
    """
    _ = _settled_position(value, lines)
    if isinstance(value, dict):
        for child in value.values():
            _settle_ranges(child, lines)
    elif isinstance(value, list):
        for child in value:
            _settle_ranges(child, lines)


def _settled_position(value: PandocJson, lines: list[str]) -> SourceRange | None:
    """Settle the range of one node, as `_settle_ranges` says, and return it."""
    position = source_position(value)
    if position is None:
        return None
    node = cast(dict[str, PandocJson], value)
    start, end = (character_point(position.start, lines), character_point(position.end, lines))
    if start != end and start.line <= len(lines):
        line = lines[start.line - 1]
        column = start.column
        while column <= len(line) and line[column - 1] == "\r":
            column += 1
        start = SourcePoint(start.line, column)
    eof = (len(lines), len(lines[-1]) + 1)
    if (start.line, start.column) <= eof < (end.line, end.column):
        end = SourcePoint(*eof)
    if node.get("t") == "Div" and end.column > 1 and end.line <= len(lines) and end.column == len(lines[end.line - 1].rstrip("\r")) + 1:
        end = SourcePoint(end.line + 1, 1)
    settled = SourceRange(start, end)
    if settled != position:
        content = cast(list[PandocJson], node["c"])
        attributes = cast(list[PandocJson], cast(list[PandocJson], content[0])[2])
        entry = cast(list[PandocJson], attributes[0])
        entry[1] = f"{start.line}:{start.column}-{end.line}:{end.column}"
    return settled


_TAB_STOP = 4
"""Pandoc's tab stop for source positions (`Text.Pandoc.Sources.updateSourcePos`)."""


@functools.lru_cache(maxsize=8)
def _expanded_columns(line: str) -> tuple[int, ...]:
    """The 1-based column at which Pandoc sees each character of `line`, and its end.

    A line has many nodes, which come one after another, so its columns are counted once.
    """
    expanded = 1
    columns: list[int] = []
    for char in line:
        columns.append(expanded)
        if char == "\t":
            expanded += _TAB_STOP - (expanded - 1) % _TAB_STOP
        elif char != "\r":
            expanded += 1
    columns.append(expanded)
    return tuple(columns)


def _character_column(line: str, column: int) -> int:
    """The 1-based character column of Pandoc's tab-expanded `column` in `line`."""
    columns = _expanded_columns(line)
    index = bisect.bisect_left(columns, column)
    return index + 1 if index < len(columns) else len(line) + 1 + column - columns[-1]


def character_point(point: SourcePoint, lines: list[str]) -> SourcePoint:
    """Map Pandoc's column to the first corresponding source boundary."""
    line = lines[point.line - 1] if point.line <= len(lines) else ""
    if "\t" not in line and "\r" not in line:
        return point
    return SourcePoint(point.line, _character_column(line, point.column))


def _point(value: str) -> SourcePoint:
    line, column = value.split(":", maxsplit=1)
    return SourcePoint(int(line), int(column))


def source_position(value: PandocJson) -> SourceRange | None:
    if not isinstance(value, dict) or value.get("t") not in {"Div", "Span"}:
        return None
    content = value.get("c")
    if not isinstance(content, list) or len(content) != 2:
        return None
    attr = content[0]
    if not isinstance(attr, list) or len(attr) != 3:
        return None
    attributes = attr[2]
    if not isinstance(attributes, list) or len(attributes) != 1:
        return None
    entry = attributes[0]
    if not isinstance(entry, list) or len(entry) != 2 or entry[0] != "data-pos":
        return None
    raw = entry[1]
    if not isinstance(raw, str):
        return None
    start, end = raw.split("-", maxsplit=1)
    return SourceRange(_point(start), _point(end))


def located_nodes(value: PandocJson, unsettled_lines: list[str] | None = None) -> list[LocatedNode]:
    """Return source annotated blocks and inlines in document order.

    The lines of the text are given for a tree whose ranges are still as Pandoc wrote
    them: the same walk then settles them.

    A bracketed literal can have several individually sourced children,
    while its own delimiters have no child positions. Retain that span.
    """
    nodes: list[LocatedNode] = []

    def visit(item: PandocJson, ancestors: tuple[str, ...]) -> None:
        position = source_position(item) if unsettled_lines is None else _settled_position(item, unsettled_lines)
        if position is not None:
            wrapper = cast(dict[str, PandocJson], item)
            content = cast(list[PandocJson], wrapper["c"])
            children = cast(list[PandocJson], content[1])
            if len(children) == 1 and isinstance(children[0], dict):
                nodes.append(LocatedNode(position, children[0], ancestors))
            elif wrapper["t"] == "Span" and len(children) > 1:
                nodes.append(LocatedNode(position, wrapper, ancestors))
        if isinstance(item, dict):
            node_type = item.get("t")
            nested_ancestors = ancestors + (node_type,) if isinstance(node_type, str) else ancestors
            for child in item.values():
                visit(child, nested_ancestors)
        elif isinstance(item, list):
            for child in item:
                visit(child, ancestors)

    visit(value, ())
    return nodes
