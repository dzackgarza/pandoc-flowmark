"""Semantic and structural lint rules for Pandoc-flavoured Markdown.

Linting is deliberately separate from formatting.  This module owns defects that
canonical rendering cannot safely decide or repair: broken references, heading
structure, malformed Pandoc/TeX/math constructs, accessibility checks, frontmatter
integrity, and explicitly requested authoring policies.

Rules operate on the same source language Flowmark formats.  Inline code/math/raw TeX
and block code/math/TeX regions are protected before syntax-oriented scans run, so a
Markdown rule never interprets TeX punctuation as Markdown punctuation.  Source ranges
are always offsets into the original string and are converted to line/column positions
by the caller.
"""

from __future__ import annotations

import mimetypes
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import cast
from urllib.parse import unquote, urlsplit

from flowmark.lint_dependencies import record_path
from flowmark.lint_engine import LintRule, RuleCheck, RuleContext, RuleFinding, RuleLevel, RuleRegistry, Suggestion
from flowmark.pandoc_lint import PandocJson, pandoc_plain, parse_pandoc_for_lint, walk_pandoc
from flowmark.pandoc_reader import LocatedNode, SourceRange, located_source_nodes, pandoc_executable, source_position
from flowmark.pandoc_source import dropped_pipe_table_cells
from flowmark.reading_cache import kept_reading
from flowmark.source_index import BoundaryIndex, LineIndex, SpanIndex


class StyleRule(StrEnum):
    """Opt-in policies that are valid Markdown but may violate house style."""

    UNORDERED_LIST_MARKER = "unordered-list-marker"
    FENCE_MARKER = "fence-marker"
    BARE_URL = "bare-url"
    HEADING_PUNCTUATION = "heading-punctuation"
    REQUIRE_H1 = "require-h1"
    NO_INLINE_HTML = "no-inline-html"


@dataclass(frozen=True)
class _Line:
    number: int
    start: int
    end: int
    raw_end: int
    text: str


@dataclass(frozen=True)
class _Fence:
    opening: _Line
    closing: _Line | None
    marker: str
    info: str
    content: tuple[_Line, ...]


@dataclass(frozen=True)
class _Frontmatter:
    opening: _Line
    closing: _Line | None
    body: tuple[_Line, ...]


_FENCE_OPEN = re.compile(r"^(?P<indent> {0,3})(?P<marker>`{3,}|~{3,})(?P<info>.*)$")
_DIV_FENCE_OPEN = re.compile(r"^(?P<indent> {0,3})(?P<marker>:{3,})(?P<info>[ \t]*[^\s:].*)$")
_TIKZ_ENVIRONMENT = re.compile(r"\\begin\{(?P<name>tikzcd|tikzpicture)\}")
_DISPLAY_COMPLEX_TEX = re.compile(
    r"(?:&|\\\\|\\begin\{|\\(?:tag|label|notag|nonumber)\b|"
    r"\\(?:sum|prod|coprod|int|iint|iiint|iiiint|oint|bigcup|bigcap|"
    r"bigoplus|bigotimes|bigsqcup|lim|limsup|liminf)(?![A-Za-z@]))"
)
_VAGUE_CLAIM = re.compile(
    r"\b(?:mixed terms vanish|the remaining terms vanish|remaining terms vanish|"
    r"the radical vanishes|the map is natural)\b",
    re.IGNORECASE,
)
_UNTYPED_MAP_NOUN = re.compile(
    r"\b(?:the inclusion|the natural map|the induced map|the restriction|"
    r"the carrier morphism)\b",
    re.IGNORECASE,
)
_OF = re.compile(r"\s+of\b", re.IGNORECASE)
_TYPED_ARROW = re.compile(
    r"\\(?:to|rightarrow|longrightarrow|hookrightarrow|longhookrightarrow|"
    r"twoheadrightarrow|mapsto|longmapsto|xrightarrow|xhookrightarrow)\b|"
    r"[→↪↠⟶]"
)
_STATEMENT_CLASSES = frozenset(
    {
        "theorem",
        "lemma",
        "corollary",
        "proposition",
        "conjecture",
        "definition",
        "exercise",
        "claim",
        "fact",
        "notation",
        "problem",
        "question",
    }
)
_PROOF_CLASSES = frozenset({"proof", "solution"})

_BARE_URL = re.compile(r"(?<![<\w])(?<!\]\()(https?://[^\s<>]+)")


def _bare_url_end(url: str) -> int:
    """Length of ``url`` without trailing punctuation, per the GFM spec's extended
    autolink rule (section 6.9): ``?!.,:*_~`` and an unbalanced ``)`` at the end
    are not part of the URL."""

    end = len(url)
    while end > 0:
        last = url[end - 1]
        if last in "?!.,:*_~" or (last == ")" and url[:end].count(")") > url[:end].count("(")):
            end -= 1
            continue
        break
    return end


_INLINE_HTML = re.compile(r"</?[A-Za-z][^>\n]*>")
_UNORDERED_MARKER = re.compile(r"^(?P<indent> *)(?P<marker>[*+-])[ \t]+")
_REPEATED_MATH_SCRIPT = re.compile(r"(?<!\\)(?P<script>[_^])(?:\\[A-Za-z@]+|\\.|\{[^{}]*\}|[A-Za-z0-9])[ \t]*(?P=script)")

_MATH_OPERATOR_NAMES = (
    "arccos",
    "arcsin",
    "arctan",
    "argmax",
    "argmin",
    "liminf",
    "limsup",
    "coker",
    "codim",
    "cosh",
    "coth",
    "csch",
    "sech",
    "sinh",
    "tanh",
    "Spec",
    "Proj",
    "Hom",
    "Ext",
    "Tor",
    "Aut",
    "End",
    "Pic",
    "Gal",
    "PGL",
    "PSL",
    "rank",
    "char",
    "dim",
    "deg",
    "det",
    "gcd",
    "lcm",
    "ker",
    "lim",
    "sup",
    "inf",
    "max",
    "min",
    "sin",
    "cos",
    "tan",
    "cot",
    "sec",
    "csc",
    "log",
    "ln",
    "exp",
    "arg",
    "GL",
    "SL",
    "SO",
    "SU",
    "Sp",
)


_LATEX_OPERATOR_COMMANDS = frozenset(
    {
        "arccos",
        "arcsin",
        "arctan",
        "arg",
        "cos",
        "cosh",
        "cot",
        "coth",
        "csc",
        "deg",
        "det",
        "dim",
        "exp",
        "gcd",
        "hom",
        "inf",
        "ker",
        "lg",
        "lim",
        "liminf",
        "limsup",
        "ln",
        "log",
        "max",
        "min",
        "Pr",
        "sec",
        "sin",
        "sinh",
        "sup",
        "tan",
        "tanh",
    }
)

_TEX_TOKEN = re.compile(r"\\[A-Za-z@]+|\{[^{}]*\}|\S")
_BARE_MATH_OPERATOR = re.compile(r"(?<![A-Za-z\\])(?P<name>" + "|".join(re.escape(name) for name in _MATH_OPERATOR_NAMES) + r")(?![A-Za-z])")
_ROMANIZED_MATH_TEXT = re.compile(
    r"\\(?:operatorname|mathrm|textrm|text|mathsf|mathtt|mathbf|mathit)\*?"
    r"[ \t]*\{(?:\\.|[^{}])*\}"
)
_LEFT_RIGHT = re.compile(r"(?<!\\)\\(?P<kind>left|right)\b")


_INCLUSION_NOTATION = re.compile(r"(?<!\\)\\(?P<name>nsubseteq|subseteq|subsetneq|subset|nsupseteq|supseteq|supsetneq|supset)(?![A-Za-z])")

_SET_OPERATION_NOTATION = re.compile(r"(?<!\\)\\(?P<name>bigcup|bigcap|bigsqcup|cup|cap|sqcup|sqcap|setminus|union|intersect|intersection)(?![A-Za-z])")

_SET_OPERATION_CONSTRUCTIONS = {
    "bigcap": "an intersection or fiber",
    "cap": "an intersection or fiber",
    "intersect": "an intersection or fiber",
    "intersection": "an intersection or fiber",
    "bigcup": "a union or quotient",
    "bigsqcup": "a union or quotient",
    "cup": "a union or quotient",
    "union": "a union or quotient",
    "sqcup": "a union or quotient",
    "sqcap": "an intersection or fiber",
    "setminus": "a complement or difference",
}

_ANY_URL = re.compile(r"https?://[^\s<>)\]]+")
_QUOTED_ATTRIBUTE_VALUE = re.compile(r'="[^"\n]*"')
_LINK_DESTINATION = re.compile(r"\]\((?P<dest>[^)\s]*)")


_TEX_IN_PROSE = re.compile(
    r"\\[A-Za-z]+"
    r"|(?<=[^\s_^~`*\\])[_^](?:\{[^{}\n]*\}|[A-Za-z0-9*](?![A-Za-z0-9_^~]))"
)

_NON_DESCRIPTIVE_LINK_TEXT = {
    "click here",
    "here",
    "link",
    "this link",
    "more",
    "read more",
    "learn more",
}

_HEADING_PUNCTUATION = frozenset(".,;:!?")


_BOLD_LABEL_MAX_WORDS = 12
_BOLD_LABEL_RUN_IN = (".", ":")
_NUMBERED_SECTION_TITLE = re.compile(r"\d+(?:\.\d+)*\.?\s")


_NUMBERED_KIND_ABBREVIATIONS = "thm|prop|lem|cor|conj|defn|def|exer|ex|rem|eqn|eq|sec|fig|tab"
_NUMBERED_KINDS = (
    "theorem|lemma|corollary|proposition|conjecture|definition|example|exercise|"
    + "remark|claim|fact|notation|note|observation|problem|question|warning|"
    + "section|chapter|part|appendix|equation|figure|table|"
    + _NUMBERED_KIND_ABBREVIATIONS
)


_CROSS_REFERENCE_ID = rf"(?:{_NUMBERED_KIND_ABBREVIATIONS}|tbl|lst):[A-Za-z0-9](?:[\w.:-]*\w)?"
_BARE_CROSS_REFERENCE = re.compile(rf"(?<![\w@#:/.-]){_CROSS_REFERENCE_ID}(?![\w:/])")
_MANUAL_NUMBER = r"\d+(?:\.\d+)*[a-z]?(?!\w|\.\d)"
_NUMBERED_LABEL = re.compile(rf"(?P<kind>(?i:{_NUMBERED_KINDS}))\.?\s+(?P<number>{_MANUAL_NUMBER})\b")
_RUN_IN_NUMBERED_LABEL = re.compile(_NUMBERED_LABEL.pattern + r"\s*(?:\([^)]*\))?\s*[.:]")
_NUMBERED_HEADING = re.compile(r"(?:§\s*)?(?P<number>\d{1,3}(?:\.\d{1,3})*)\.?\s" + rf"|(?P<kind>(?i:{_NUMBERED_KINDS}))\.?\s+(?P<label_number>{_MANUAL_NUMBER})")
_NUMBERED_REFERENCE = re.compile(rf"(?<![\w#@:])(?:(?P<kind>(?i:{_NUMBERED_KINDS}))\.?\s+\(?|§\s*)" + rf"(?P<number>{_MANUAL_NUMBER})\)?")

_SECTION_KINDS = frozenset({"section", "sec", "chapter", "part", "appendix"})
_EQUATION_KINDS = frozenset({"equation", "eqn", "eq"})


def _numbering_family(kind: str | None, unnamed: str) -> str:
    """The counter a kind word belongs to; ``unnamed`` when no word is given."""
    if kind is None:
        return unnamed
    kind = kind.casefold()
    if kind in _SECTION_KINDS:
        return "section"
    if kind in _EQUATION_KINDS:
        return "equation"
    return "item"


_EQUATION_TAG = re.compile(r"\\tag\*?\s*\{\s*(?P<number>" + _MANUAL_NUMBER + r")\s*\}")

_EXTERNAL_SOURCE = re.compile(r"\s+(?:of|in|from)\s+[\[@]")


_YAML_KEY = re.compile(r"[a-z_][A-Za-z0-9_-]*:")

_ROOTED_PATH = re.compile(r"(?:~|\.{1,3}|…)?/[\w.~-]")
_FILE_EXTENSION = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}")
_BARE_FILE_NAME = re.compile(r"[\w.-]+")

_FILE_TYPES = mimetypes.MimeTypes()


_THEOREM_ENVIRONMENTS = frozenset(
    {
        "theorem",
        "lemma",
        "corollary",
        "proposition",
        "conjecture",
        "definition",
        "example",
        "exercise",
        "proof",
        "remark",
        "solution",
        "claim",
        "fact",
        "notation",
        "note",
        "observation",
        "problem",
        "question",
        "warning",
    }
)


def _lines(text: str) -> list[_Line]:
    raw_lines = text.split("\n")
    if text.endswith("\n"):
        raw_lines.pop()
    result: list[_Line] = []
    offset = 0
    for number, raw in enumerate(raw_lines, 1):
        visible = raw.rstrip("\r")
        raw_end = offset + len(raw) + int(offset + len(raw) < len(text))
        result.append(
            _Line(
                number=number,
                start=offset,
                end=offset + len(visible),
                raw_end=raw_end,
                text=visible,
            )
        )
        offset = raw_end
    return result


def _frontmatter(lines: list[_Line]) -> _Frontmatter | None:
    start = 0
    while start < len(lines) and not lines[start].text.strip():
        start += 1
    if start >= len(lines) or lines[start].text.strip() != "---":
        return None
    body: list[_Line] = []
    for index in range(start + 1, len(lines)):
        if lines[index].text.strip() in {"---", "..."}:
            return _Frontmatter(lines[start], lines[index], tuple(body))
        body.append(lines[index])
    return _Frontmatter(lines[start], None, tuple(body))


def _fence_from_span(lines: list[_Line], starts: list[int], start: int, end: int) -> _Fence | None:
    """Read only the delimiters of a source-positioned block."""
    first = bisect_right(starts, start) - 1
    last = bisect_right(starts, end - 1) - 1
    line = lines[first]
    opening = _Line(line.number, start, line.end, line.raw_end, line.text[start - line.start :])
    match = _FENCE_OPEN.fullmatch(opening.text.replace("\r", ""))
    if match is None:
        return None
    marker = match.group("marker")
    info = match.group("info").strip()
    if marker[0] == "`" and "`" in info:
        return None
    closing_text = lines[last].text[: end - lines[last].start].replace("\r", "")
    while last > first and not closing_text.strip(" \t>"):
        last -= 1
        closing_text = lines[last].text.replace("\r", "")
    if (
        last <= first
        or re.fullmatch(
            rf"{re.escape(marker[0])}{{{len(marker)},}}[ \t]*",
            closing_text.lstrip(" \t>"),
        )
        is None
    ):
        return None
    return _Fence(opening, lines[last], marker, info, tuple(lines[first + 1 : last]))


def _fences(text: str) -> list[_Fence]:
    """Authored fences, not indented CodeBlocks or fence-looking prose."""
    lines = _lines(text)
    starts = [line.start for line in lines]
    result: list[_Fence] = []
    for node, start, end in _pandoc_source_spans(text):
        if node.get("t") == "CodeBlock" and (fence := _fence_from_span(lines, starts, start, end)) is not None:
            result.append(fence)
    return result


def _mark(protected: bytearray, start: int, end: int) -> None:
    if end <= start:
        return
    protected[start:end] = b"\x01" * (end - start)


_TEX_COMMAND_WITH_GROUP = re.compile(r"\\[a-zA-Z]+(?:\[[^\[\]\n]*\])*(?=\{)")
_RAW_TEX_GROUP_DEPTH = 3


def _build_protected_map(text: str, frontmatter: _Frontmatter | None) -> bytearray:
    protected = bytearray(len(text))
    if frontmatter is not None and frontmatter.closing is not None:
        _mark(protected, frontmatter.opening.start, frontmatter.closing.raw_end)

    for node, start, end in _pandoc_source_spans(text):
        if node.get("t") in {"Math", "CodeBlock"} or _is_literal_inline(node) or _is_structural_raw_tex(node):
            _mark(protected, start, end)
        elif node.get("t") == "Div":
            line_end = text.find("\n", start, end)
            opener_end = end if line_end < 0 else line_end
            for value in _QUOTED_ATTRIBUTE_VALUE.finditer(text, start, opener_end):
                _mark(protected, value.start(), value.end())
    for start, end in _footnote_labels(text):
        _mark(protected, start, end)

    for start, end in _raw_tex_commands(text):
        _mark(protected, start, end)
    return protected


def _raw_tex_commands(text: str) -> list[tuple[int, int]]:
    """
    Each control word with its options in brackets and the brace groups that follow
    it, groups nested at most three deep.
    """
    groups: dict[int, tuple[int, int]] = {}
    """End and nesting depth of each closed brace group, by its opening offset."""
    open_groups: list[list[int]] = []
    for brace in re.finditer(r"[{}]", text):
        if brace.group() == "{":
            open_groups.append([brace.start(), 1])
        elif open_groups:
            opening, depth = open_groups.pop()
            groups[opening] = (brace.end(), depth)
            if open_groups:
                open_groups[-1][1] = max(open_groups[-1][1], depth + 1)
    commands: list[tuple[int, int]] = []
    reached = 0
    for command in _TEX_COMMAND_WITH_GROUP.finditer(text):
        if command.start() < reached:
            continue
        end = command.end()
        while (group := groups.get(end)) is not None and group[1] <= _RAW_TEX_GROUP_DEPTH:
            end = group[0]
        if end > command.end():
            commands.append((command.start(), end))
            reached = end
    return commands


_FOOTNOTE_MARKER_WITH_COLON = re.compile(r"(?P<marker>\[\^[^\]\s]+\]):")


def _footnote_labels(text: str) -> list[tuple[int, int]]:
    """
    Source span of each footnote label: the marker `[^label]` of a reference note,
    and the `[^label]:` that opens its definition. Pandoc reads a label as syntax,
    never as text, and gives the definition label no range; outside code, each
    `[^label]:` for a label that Pandoc read as a note is that definition or a
    marker before a colon.
    """
    labels: list[tuple[int, int]] = []
    markers: set[str] = set()
    for node, start, end in _pandoc_source_spans(text):
        if node.get("t") == "Note" and text.startswith("[^", start):
            labels.append((start, end))
            markers.add(text[start:end])
    labels.extend((match.start(), match.end()) for match in _FOOTNOTE_MARKER_WITH_COLON.finditer(text) if match.group("marker") in markers)
    return labels


def _build_literal_protected_map(text: str, frontmatter: _Frontmatter | None) -> bytearray:
    """Protect regions where TeX-looking source is literal rather than authored TeX."""
    protected = bytearray(len(text))
    if frontmatter is not None and frontmatter.closing is not None:
        _mark(protected, frontmatter.opening.start, frontmatter.closing.raw_end)
    for node, start, end in _pandoc_source_spans(text):
        if node.get("t") == "CodeBlock" or _is_literal_inline(node):
            _mark(protected, start, end)
    return protected


@kept_reading
def _located_spans(text: str) -> tuple[tuple[LocatedNode, int, int], ...]:
    """Each source node of `text` with its offsets, computed once for all rules."""
    starts = [line.start for line in _lines(text)] + [len(text)]
    return tuple(
        (
            located,
            starts[located.source_range.start.line - 1] + located.source_range.start.column - 1,
            starts[located.source_range.end.line - 1] + located.source_range.end.column - 1,
        )
        for located in located_source_nodes(text, pandoc_executable())
    )


@kept_reading
def _pandoc_source_spans(text: str) -> tuple[tuple[dict[str, PandocJson], int, int], ...]:
    """Each Pandoc node with its source offsets, from pandoc-flowmark's positions."""
    return tuple((located.node, start, end) for located, start, end in _located_spans(text))


def _is_structural_raw_tex(node: dict[str, PandocJson]) -> bool:
    content = node.get("c")
    return (
        node.get("t") in {"RawBlock", "RawInline"}
        and isinstance(content, list)
        and len(content) == 2
        and content[0] in ("tex", "latex")
        and isinstance(content[1], str)
        and (node.get("t") == "RawBlock" or content[1].lstrip().startswith("\\begin{"))
    )


def _is_literal_inline(node: dict[str, PandocJson]) -> bool:
    """Whether Pandoc reads the node's source literally: inline code or raw HTML."""
    kind = node.get("t")
    if kind == "Code":
        return True
    content = node.get("c")
    return kind in {"RawInline", "RawBlock"} and isinstance(content, list) and content[0] == "html"


@kept_reading
def _math_regions(text: str) -> tuple[tuple[int, int], ...]:
    """Source span of the TeX inside each Pandoc ``Math`` node, delimiters excluded."""
    regions: list[tuple[int, int]] = []
    for node, start, end in _pandoc_source_spans(text):
        if node.get("t") != "Math":
            continue

        width = 1 if text.startswith("$", start) and not text.startswith("$$", start) else 2
        regions.append((start + width, end - width))
    return tuple(regions)


def _mask_romanized_math(text: str) -> str:
    """Mask explicit text/operator wrappers while preserving source offsets."""
    chars = list(text)
    for match in _ROMANIZED_MATH_TEXT.finditer(text):
        chars[match.start() : match.end()] = " " * (match.end() - match.start())
    return "".join(chars)


def _mask_tex_comments(text: str) -> str:
    """Blank TeX comments while preserving offsets/newlines."""
    chars = list(text)
    index = 0
    while index < len(chars):
        if chars[index] != "%":
            index += 1
            continue
        backslashes = 0
        probe = index - 1
        while probe >= 0 and chars[probe] == "\\":
            backslashes += 1
            probe -= 1
        if backslashes % 2 == 1:
            index += 1
            continue
        end = text.find("\n", index)
        if end < 0:
            end = len(chars)
        chars[index:end] = " " * (end - index)
        index = end
    return "".join(chars)


def _tex_group_findings(source: str, source_offset: int) -> list[RuleFinding]:
    """Check TeX grouping and left/right pairing inside one math region."""
    findings: list[RuleFinding] = []
    visible = _mask_tex_comments(source)
    groups: list[int] = []
    index = 0
    while index < len(visible):
        char = visible[index]
        if char == "\\" and index + 1 < len(visible) and visible[index + 1] in "{}%":
            index += 2
            continue
        if char == "{":
            groups.append(index)
        elif char == "}":
            if groups:
                groups.pop()
            else:
                findings.append(
                    RuleFinding(
                        "math/unmatched-group-close",
                        "error",
                        "`}` has no matching `{`.",
                        source_offset + index,
                        source_offset + index + 1,
                    )
                )
        index += 1
    for opening in groups:
        findings.append(
            RuleFinding(
                "math/unclosed-group",
                "error",
                "`{` is never closed.",
                source_offset + opening,
                source_offset + opening + 1,
            )
        )

    left_stack: list[re.Match[str]] = []
    for match in _LEFT_RIGHT.finditer(visible):
        if match.group("kind") == "left":
            left_stack.append(match)
        elif left_stack:
            left_stack.pop()
        else:
            findings.append(
                RuleFinding(
                    "math/unmatched-right",
                    "error",
                    "`\\right` has no matching `\\left`.",
                    source_offset + match.start(),
                    source_offset + match.end(),
                )
            )
    for match in left_stack:
        findings.append(
            RuleFinding(
                "math/unclosed-left",
                "error",
                "`\\left` has no matching `\\right`.",
                source_offset + match.start(),
                source_offset + match.end(),
            )
        )
    return findings


def _mathematical_findings(text: str) -> list[RuleFinding]:
    """High-confidence TeX/math diagnostics that normalization cannot repair."""
    findings: list[RuleFinding] = []
    for start, end in _math_regions(text):
        source = text[start:end]
        findings.extend(_tex_group_findings(source, start))
        for match in _REPEATED_MATH_SCRIPT.finditer(source):
            script = match.group("script")
            second = start + match.end() - 1
            kind = "subscript" if script == "_" else "superscript"

            argument = _TEX_TOKEN.match(source, match.end())
            authored = match.group(0) + (argument.group(0) if argument else "")
            findings.append(
                RuleFinding(
                    f"math/repeated-{kind}",
                    "error",
                    f"Double {kind} in `{authored}`: TeX rejects two `{script}` in a row. " + f"Add braces to show which {kind} is nested.",
                    second,
                    second + 1,
                )
            )

        visible = _mask_romanized_math(source)
        for match in _BARE_MATH_OPERATOR.finditer(visible):
            name = match.group("name")
            command = f"\\{name}" if name in _LATEX_OPERATOR_COMMANDS else f"\\operatorname{{{name}}}"
            fix = Suggestion(f"Use `{command}`", command)
            findings.append(
                RuleFinding(
                    "math/bare-operator",
                    "warning",
                    f"`{name}` is typeset as a product of italic variables. " + f"For the operator, write `{command}`.",
                    start + match.start("name"),
                    start + match.end("name"),
                    suggestions=(fix,),
                    fix=fix,
                )
            )
    return findings


def _notation_policy_findings(text: str) -> list[RuleFinding]:
    """Inclusion and set-operation notation must be written as named mathematics.

    House style names maps and squares, not element-level set relations: an
    inclusion is a monomorphism, an intersection/fiber is a pullback square, and
    a union/quotient is a pushout square. The rules flag the notation and name
    the intended construction; they do not auto-fix, because the replacement
    needs the surrounding maps, which only the author can supply.
    """
    findings: list[RuleFinding] = []
    for start, end in _math_regions(text):
        visible = _mask_tex_comments(text[start:end])
        for match in _INCLUSION_NOTATION.finditer(visible):
            command = f"\\{match.group('name')}"
            findings.append(
                RuleFinding(
                    "math/subset-notation",
                    "warning",
                    f"`{command}` states an inclusion as a set relation. "
                    + "Name the morphism instead: give the inclusion as a "
                    + "monomorphism `$A \\injects B$` or name the subobject.",
                    start + match.start(),
                    start + match.end(),
                )
            )
        for match in _SET_OPERATION_NOTATION.finditer(visible):
            command = f"\\{match.group('name')}"
            construction = _SET_OPERATION_CONSTRUCTIONS[match.group("name")]
            findings.append(
                RuleFinding(
                    "math/set-operation-notation",
                    "warning",
                    f"`{command}` builds {construction} with set operations. "
                    + "Express it as a diagram instead: author the pullback "
                    + "(intersection, fiber, difference) or pushout (union, "
                    + "quotient) square in a `tikzcd` fence, naming the maps.",
                    start + match.start(),
                    start + match.end(),
                )
            )
    return findings


def _tikz_environment_findings(text: str, literal: bytearray) -> list[RuleFinding]:
    """Report diagram environments embedded in Markdown math."""

    findings: list[RuleFinding] = []
    math = SpanIndex(_math_regions(text))
    for match in _TIKZ_ENVIRONMENT.finditer(text):
        if _overlaps(literal, match.start(), match.end()) or not math.holds(match.start()):
            continue
        environment = match.group("name")
        findings.append(
            RuleFinding(
                "tikz/environment-wrapper",
                "error",
                f"Place the complete {environment} environment in its own Markdown block outside math delimiters.",
                match.start(),
                match.end(),
            )
        )
    return findings


def _display_math_economy_findings(text: str) -> list[RuleFinding]:
    """Short single expressions do not need display-math structure."""

    findings: list[RuleFinding] = []
    for node, start, end in _pandoc_source_spans(text):
        if node.get("t") != "Math":
            continue
        content = node.get("c")
        if not isinstance(content, list) or len(content) != 2 or not isinstance(content[0], dict) or content[0].get("t") != "DisplayMath" or not isinstance(content[1], str):
            continue
        body = content[1].strip()
        compact = " ".join(body.split())
        arrow_count = len(
            re.findall(
                r"\\(?:too|to|longrightarrow|xrightarrow|injects|twoheadrightarrow)\b",
                body,
            )
        )
        preceding_context = text[max(0, start - 160) : start].lower()
        structural_sequence = arrow_count >= 2 and (
            re.match(r"^\s*0(?:\s|\\)", body) is not None
            or re.search(
                r"\\(?:too|to|longrightarrow|xrightarrow|injects|twoheadrightarrow)\s*0[.,;:]?\s*$",
                body,
            )
            is not None
            or re.search(
                r"\b(?:short\s+)?(?:exact|kernel|cokernel|fiber|cofiber)\s+sequence\b",
                preceding_context,
            )
            is not None
        )
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        if line_end < 0:
            line_end = len(text)
        if text[line_start:start].strip() or text[end:line_end].strip():
            continue
        if not compact or len(compact) > 60 or "\n" in body or structural_sequence or _DISPLAY_COMPLEX_TEX.search(body) is not None:
            continue
        if re.match(r"[ \t]*\{[#.]", text[end : end + 96]) is not None:
            continue
        findings.append(
            RuleFinding(
                "math/display-economy",
                "warning",
                f"Display math contains only the short inline-safe expression `{compact}`. " + "Use inline math unless display structure is required.",
                start,
                end,
            )
        )
    return findings


_SEQUENCE_NAME = re.compile(r"\b(?:short\s+)?(?:exact|kernel|cokernel|fiber|cofiber)\s+sequence\b", re.IGNORECASE)


def _inline_structural_sequence_findings(text: str) -> list[RuleFinding]:
    """Exact and related structural sequences belong in display math."""

    findings: list[RuleFinding] = []
    sentences = BoundaryIndex(text, r"[.?!;]")
    announced = [(match.start(), match.end()) for match in _SEQUENCE_NAME.finditer(text)]
    announced_ends = [end for _start, end in announced]
    for node, start, end in _pandoc_source_spans(text):
        if node.get("t") != "Math":
            continue
        content = node.get("c")
        if not isinstance(content, list) or len(content) != 2 or not isinstance(content[0], dict) or content[0].get("t") != "InlineMath" or not isinstance(content[1], str):
            continue
        body = content[1].strip()
        arrow_count = len(re.findall(r"\\(?:too|to|longrightarrow|xrightarrow|injects|twoheadrightarrow)\b", body))
        sentence_start, _sentence_end = sentences.around(start, end)
        last_announced = bisect_right(announced_ends, start) - 1
        structural_sequence = arrow_count >= 2 and (
            re.match(r"^\s*0(?:\s|\\)", body) is not None
            or re.search(r"\\(?:too|to|longrightarrow|xrightarrow|injects|twoheadrightarrow)\s*0[.,;:]?\s*$", body) is not None
            or (last_announced >= 0 and announced[last_announced][0] >= sentence_start)
        )
        if not structural_sequence:
            continue
        findings.append(
            RuleFinding(
                "math/structural-sequence-display",
                "error",
                "Exact, kernel, cokernel, fiber, and cofiber sequences must use display math.",
                start,
                end,
            )
        )
    return findings


def _prose_precision_findings(text: str, protected: bytearray) -> list[RuleFinding]:
    math_regions = sorted(_math_regions(text))
    math_ends = [end for _start, end in math_regions]
    math = SpanIndex(math_regions)
    clauses = BoundaryIndex(text, r"[.?!;\n]")
    paragraphs = BoundaryIndex(text, r"\n\n+")
    findings: list[RuleFinding] = []
    for match in _VAGUE_CLAIM.finditer(text):
        if _overlaps(protected, match.start(), match.end()):
            continue
        if math.meets(*clauses.around(match.start(), match.end())):
            continue
        findings.append(
            RuleFinding(
                "prose/untyped-vague-claim",
                "warning",
                f'"{match.group(0)}" names no mathematical component or map in its clause. ' + "Name the map, component, or term that has the asserted property.",
                match.start(),
                match.end(),
            )
        )

    for match in _UNTYPED_MAP_NOUN.finditer(text):
        if _overlaps(protected, match.start(), match.end()):
            continue
        if match.group(0).casefold() == "the restriction" and _OF.match(text, match.end()) is not None:
            continue
        paragraph_start, paragraph_end = paragraphs.around(match.start(), match.end())
        typed_nearby = False
        for index in range(bisect_left(math_ends, match.start() - 240), len(math_regions)):
            region_start, region_end = math_regions[index]
            if region_start > min(match.end() + 240, paragraph_end):
                break
            if paragraph_start <= region_start and region_end <= paragraph_end and _TYPED_ARROW.search(text, region_start, region_end) is not None:
                typed_nearby = True
                break
        if typed_nearby:
            continue
        findings.append(
            RuleFinding(
                "prose/untyped-map-reference",
                "warning",
                f'"{match.group(0)}" does not have a nearby typed arrow. ' + "Introduce the map explicitly, e.g. `$f:X\\to Y$`.",
                match.start(),
                match.end(),
            )
        )
    return findings


def _statement_structure_findings(text: str, literal: bytearray) -> list[RuleFinding]:
    """Local statement/proof nesting that can be decided from block structure alone."""

    divs: list[tuple[int, int, frozenset[str]]] = []
    for node, start, end in _pandoc_source_spans(text):
        if node.get("t") != "Div":
            continue
        content = node.get("c")
        if not isinstance(content, list) or not content:
            continue
        attr = _pandoc_attr(content[0])
        if attr is None:
            continue
        divs.append((start, end, frozenset(item.casefold() for item in attr[1])))

    findings: list[RuleFinding] = []
    divs.sort(key=lambda div: (div[0], -div[1]))
    for position, (outer_start, outer_end, outer_classes) in enumerate(divs):
        statement = next((item for item in outer_classes if item in _STATEMENT_CLASSES), None)
        if statement is None:
            continue
        children: list[tuple[int, int, frozenset[str]]] = []
        for index in range(position + 1, len(divs)):
            if divs[index][0] >= outer_end:
                break
            if divs[index][0] > outer_start and divs[index][1] <= outer_end:
                children.append(divs[index])
        for inner_start, _inner_end, inner_classes in children:
            proof = next((item for item in inner_classes if item in _PROOF_CLASSES), None)
            example = "example" if "example" in inner_classes else None
            if proof is None and not (statement == "definition" and example is not None):
                continue
            line_end = text.find("\n", inner_start, outer_end)
            finding_end = outer_end if line_end < 0 else line_end
            nested = proof or example or "block"
            findings.append(
                RuleFinding(
                    "structure/statement-boundary",
                    "warning",
                    f"A `.{nested}` block is nested inside the `.{statement}` statement. " + "Close the statement before starting the proof/example block.",
                    inner_start,
                    finding_end,
                )
            )

        child_ranges = SpanIndex((start, end) for start, end, _classes in children)
        fragment = text[outer_start:outer_end]
        raw_environment = re.compile(r"\\begin\{(?P<name>proof|solution|example)\}")
        for match in raw_environment.finditer(fragment):
            absolute_start = outer_start + match.start()
            absolute_end = outer_start + match.end()
            if child_ranges.holds(absolute_start):
                continue
            name = match.group("name")
            if name == "example" and statement != "definition":
                continue
            findings.append(
                RuleFinding(
                    "structure/statement-boundary",
                    "warning",
                    f"`\\begin{{{name}}}` occurs inside the `.{statement}` statement. " + "Close the statement before starting that environment.",
                    absolute_start,
                    absolute_end,
                )
            )

        proof_marker = re.compile(r"(?im)^[ \t]*(?:\*\*|__)?Proof\.(?:\*\*|__)?(?:[ \t]+|$)")
        for match in proof_marker.finditer(fragment):
            absolute_start = outer_start + match.start()
            absolute_end = outer_start + match.end()
            if _overlaps(literal, absolute_start, absolute_end) or child_ranges.holds(absolute_start):
                continue
            findings.append(
                RuleFinding(
                    "structure/statement-boundary",
                    "warning",
                    f"An explicit `Proof.` marker occurs inside the `.{statement}` statement. " + "Close the statement and put the proof in a sibling proof block.",
                    absolute_start,
                    absolute_end,
                )
            )
    return findings


_NON_ASCII = re.compile(r"[^\x00-\x7f]")


def _is_math_symbol(char: str) -> bool:
    """A non-ASCII character that writes mathematics: `⊗`, `→`, `α`, `ℓ`, `²`, `𝔤`."""
    code = ord(char)
    return unicodedata.category(char) == "Sm" or 0x0370 <= code <= 0x03FF or 0x2070 <= code <= 0x209F or 0x2100 <= code <= 0x214F or 0x1D400 <= code <= 0x1D7FF or char in "²³¹"


def _math_notation_findings(text: str, protected: bytearray, fences: list[_Fence]) -> list[RuleFinding]:
    """
    Report mathematics written outside math mode, and Unicode math symbols.

    Outside math, pandoc reads TeX notation as Markdown: `_` delimits emphasis,
    and a bare control word such as `\\sum` is raw TeX, which HTML output drops.
    Unicode symbols render as text, not as mathematics, and fail under pdflatex,
    so they are reported in prose, math and unnamed fences, except in parsed
    HTML comments and inline code spans, in a fenced block that declares a
    language (Lean's syntax uses `∀` and `→`), and in invisible footnote labels.
    `protected` covers code, math, raw TeX, comments, footnote labels and front
    matter for the TeX-notation check.
    """
    in_language = bytearray(len(text))
    for fence in fences:
        if fence.info:
            last = fence.closing or (fence.content[-1] if fence.content else fence.opening)
            _mark(in_language, fence.opening.start, last.raw_end)
    urls = bytearray(len(text))
    for match in _ANY_URL.finditer(text):
        _mark(urls, match.start(), match.end())
    for match in _LINK_DESTINATION.finditer(text):
        _mark(urls, match.start("dest"), match.end("dest"))
    labels = bytearray(len(text))
    for start, end in _footnote_labels(text):
        _mark(labels, start, end)

    literals = bytearray(len(text))
    for node, start, end in _pandoc_source_spans(text):
        if not _is_literal_inline(node):
            continue
        if node.get("t") == "Code" or text.startswith("<!--", start):
            _mark(literals, start, end)

    findings: list[RuleFinding] = []
    for match in _TEX_IN_PROSE.finditer(text):
        start, end = match.start(), match.end()
        if _overlaps(protected, start, end) or _overlaps(urls, start, end):
            continue
        tex = match.group(0)
        findings.append(RuleFinding("math/outside-math-mode", "warning", f"`{tex}` is TeX outside math mode. Put the expression in `$…$`.", start, end))
    for symbol in _NON_ASCII.finditer(text):
        offset, char = symbol.start(), symbol.group()
        if not _is_math_symbol(char) or in_language[offset] or urls[offset] or labels[offset] or literals[offset]:
            continue
        findings.append(
            RuleFinding(
                "math/unicode-symbol",
                "warning",
                f"Unicode math symbol `{char}` (U+{ord(char):04X}). Write it as TeX inside `$…$`.",
                offset,
                offset + 1,
            )
        )
    return findings


def _overlaps(protected: bytearray, start: int, end: int) -> bool:
    return protected.find(1, start, end) >= 0


def _pandoc_attr(
    value: PandocJson,
) -> tuple[str, list[str], list[tuple[str, str]]] | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    identifier, classes, key_values = value
    if not isinstance(identifier, str) or not isinstance(classes, list) or not isinstance(key_values, list):
        return None
    parsed_classes = [item for item in classes if isinstance(item, str)]
    parsed_key_values: list[tuple[str, str]] = []
    for item in key_values:
        if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str) and isinstance(item[1], str):
            parsed_key_values.append((item[0], item[1]))
    return identifier, parsed_classes, parsed_key_values


def _pandoc_node_attr(
    node: dict[str, PandocJson],
) -> tuple[str, list[str], list[tuple[str, str]]] | None:
    kind = node.get("t")
    content = node.get("c")
    if not isinstance(content, list):
        return None
    attr_index = {
        "Header": 1,
        "CodeBlock": 0,
        "Div": 0,
        "Span": 0,
        "Link": 0,
        "Image": 0,
        "Table": 0,
    }.get(kind if isinstance(kind, str) else "")
    if attr_index is None or attr_index >= len(content):
        return None
    return _pandoc_attr(content[attr_index])


def _fenced_divs(text: str) -> list[tuple[list[tuple[str, str]], int, int, int]]:
    """Authored fenced Div attributes, opener span, and full block end."""
    result: list[tuple[list[tuple[str, str]], int, int, int]] = []
    for node, start, end in _pandoc_source_spans(text):
        if node.get("t") != "Div":
            continue
        attr = _pandoc_node_attr(node)
        if attr is None:
            continue
        line_end = text.find("\n", start, end)
        opener_end = end if line_end < 0 else line_end
        if _DIV_FENCE_OPEN.fullmatch(text[start:opener_end].replace("\r", "")):
            result.append((attr[2], start, opener_end, end))
    return result


def _located_headings(text: str) -> list[tuple[int, str, int, int]]:
    result: list[tuple[int, str, int, int]] = []
    for node, start, end in _pandoc_source_spans(text):
        content = node.get("c")
        if node.get("t") != "Header" or not isinstance(content, list) or len(content) != 3:
            continue
        level = content[0]
        if isinstance(level, int):
            title = " ".join(pandoc_plain(content[2]).split())
            result.append((level, title, start, start + len(text[start:end].rstrip())))
    return result


@dataclass(frozen=True)
class PlacedNode:
    """A Pandoc node of the linted document and the source span that Pandoc read it from.

    A Div's span is its opening line, which holds its attributes. Pandoc gives a
    metadata value no position, and reads a metadata block anywhere in the text: its
    span is the front matter, or the whole text without one.
    """

    node: dict[str, PandocJson]
    start: int
    end: int
    in_metadata: bool = False

    def locate(self, text: str, needles: tuple[str, ...]) -> tuple[int, int]:
        """The first of `needles` inside the node's own source, or that whole source.

        A metadata value that its block spells another way is reported at the start of the block.
        """
        start, end = _locate_after(text, needles, self.start, self.end)
        if end > start:
            return start, end
        return self.start, self.start if self.in_metadata else self.end


type _NodeKey = tuple[str, ...]


def _node_key(node: dict[str, PandocJson]) -> _NodeKey | None:
    """What identifies a node in both readings of a text; None for a node that no rule places."""
    kind = node.get("t")
    content = node.get("c")
    if not isinstance(kind, str) or not isinstance(content, list):
        return None
    if kind == "Cite":
        citations = content[0]
        assert isinstance(citations, list), "Pandoc writes a Cite's citations as a list"
        return (kind, *(str(citation["citationId"]) for citation in citations if isinstance(citation, dict)))
    if kind in {"RawInline", "RawBlock"}:
        return (kind, str(content[1])) if content[0] in ("tex", "latex") else None
    attr = _pandoc_node_attr(node)
    if attr is None:
        return None
    target = content[2] if kind in {"Link", "Image"} else None
    return (kind, attr[0], *attr[1], str(target[0]) if isinstance(target, list) else "")


def _body_spans(text: str) -> dict[_NodeKey, deque[tuple[int, int]]]:
    """Source spans of the keyed body nodes, in document order under each key."""
    spans: dict[_NodeKey, deque[tuple[int, int]]] = {}

    def add(node: dict[str, PandocJson], start: int, end: int) -> None:
        key = _node_key(node)
        if key is not None:
            spans.setdefault(key, deque()).append((start, end))

    source_spans = _pandoc_source_spans(text)
    placed = {id(node) for node, _start, _end in source_spans}
    for node, start, end in source_spans:
        if node.get("t") == "Div":
            line_end = text.find("\n", start, end)
            end = end if line_end < 0 else line_end
        add(node, start, end)
        if node.get("t") == "Figure":
            for image in walk_pandoc(node.get("c")):
                if image.get("t") == "Image" and id(image) not in placed:
                    add(image, start, end)
    return spans


def placed_nodes(context: RuleContext) -> tuple[PlacedNode, ...]:
    """The nodes that carry attributes, targets, citations or raw TeX, each with its source span.

    The nodes come from the lint reading, which keeps an HTML `<div>` raw, and the
    spans from the reading with source positions, matched by what both readings say
    of a node. So a rule looks for a construct in the construct's own source and never
    in the rest of the document.
    """
    key = "flowmark/placed-nodes"
    cached = context.cache.get(key)
    if isinstance(cached, tuple):
        return cast("tuple[PlacedNode, ...]", cached)
    text = context.text
    frontmatter = _frontmatter(_lines(text))
    metadata = (0, len(text)) if frontmatter is None or frontmatter.closing is None else (frontmatter.opening.start, frontmatter.closing.end)
    result = [PlacedNode(node, *metadata, in_metadata=True) for node in walk_pandoc(context.pandoc_document.get("meta")) if _node_key(node) is not None]
    spans = _body_spans(text)
    reached = 0
    for node in walk_pandoc(context.pandoc_document.get("blocks")):
        node_key = _node_key(node)
        if node_key is None:
            continue
        queue = spans.get(node_key)
        start, end = queue.popleft() if queue else (reached, reached)
        reached = start
        result.append(PlacedNode(node, start, end))
    placed = tuple(result)
    context.cache[key] = placed
    return placed


def _pandoc_identifiers(document: dict[str, PandocJson]) -> set[str]:
    attributes = (_pandoc_node_attr(node) for node in walk_pandoc(document))
    return {attr[0] for attr in attributes if attr is not None and attr[0]}


def _locate_after(text: str, needles: tuple[str, ...], start: int, end: int) -> tuple[int, int]:
    """The first of `needles` in `text[start:end]`, or an empty span when none is there."""
    best: tuple[int, int] | None = None
    for needle in needles:
        if not needle:
            continue
        offset = text.find(needle, start, end)
        if offset < 0:
            continue
        candidate = (offset, offset + len(needle))
        if best is None or candidate[0] < best[0]:
            best = candidate
    return best or (0, 0)


def _meta_strings(value: PandocJson) -> list[str]:
    """Flatten scalar/list metadata values exactly as exposed by Pandoc JSON."""
    if not isinstance(value, dict):
        return []
    kind = value.get("t")
    content = value.get("c")
    if kind == "MetaString" and isinstance(content, str):
        return [content]
    if kind == "MetaInlines":
        return [" ".join(pandoc_plain(content).split())]
    if kind == "MetaList" and isinstance(content, list):
        result: list[str] = []
        for item in content:
            result.extend(_meta_strings(item))
        return result
    return []


def _pandoc_resource_findings(
    text: str,
    pandoc_document: dict[str, PandocJson],
    source_path: Path | None,
) -> list[RuleFinding]:
    if source_path is None:
        return []
    meta = pandoc_document.get("meta")
    if not isinstance(meta, dict):
        return []
    findings: list[RuleFinding] = []
    search_from = 0
    for key in (
        "bibliography",
        "csl",
        "template",
        "include-in-header",
        "include-before-body",
        "include-after-body",
    ):
        value = meta.get(key)
        if value is None:
            continue
        for resource in _meta_strings(value):
            if not _is_explicit_local_resource(resource):
                continue
            if record_path(_resolve_local_resource(source_path, resource)).exists():
                continue
            start, end = _locate_after(text, (resource,), search_from, len(text))
            if end > start:
                search_from = end
            findings.append(
                RuleFinding(
                    "pandoc/missing-resource",
                    "warning",
                    f"Can't find the `{key}` file `{resource}` relative to this document.",
                    start,
                    end,
                    data={"resource": resource, "metadata_key": key},
                )
            )
    return findings


@kept_reading
def _labelable_paragraphs(text: str) -> tuple[tuple[list[PandocJson], int, int, list[PandocJson]], ...]:
    """Paragraph inlines, paragraph bounds and original positioned inlines."""
    result: list[tuple[list[PandocJson], int, int, list[PandocJson]]] = []
    starts = [line.start for line in _lines(text)] + [len(text)]
    for located, start, end in _located_spans(text):
        content = located.node.get("c")
        if located.node.get("t") != "Para" or any(kind not in {"Div", "BlockQuote"} for kind in located.ancestors):
            continue
        if not isinstance(content, list) or not content:
            continue
        position = source_position(content[0])
        if position is not None:
            start = starts[position.start.line - 1] + position.start.column - 1
        inlines: list[PandocJson] = []
        for inline in content:
            children = [inline]
            if source_position(inline) is not None and isinstance(inline, dict):
                wrapper = inline.get("c")
                if isinstance(wrapper, list) and len(wrapper) == 2 and isinstance(wrapper[1], list):
                    children = wrapper[1]
            for child in children:
                previous = inlines[-1] if inlines else None
                if isinstance(previous, dict) and previous.get("t") == "Str" and isinstance(child, dict) and child.get("t") == "Str":
                    inlines[-1] = {
                        "t": "Str",
                        "c": str(previous["c"]) + str(child["c"]),
                    }
                else:
                    inlines.append(child)
        if inlines:
            result.append((inlines, start, end, content))
    return tuple(result)


def _bold_label(inlines: list[PandocJson]) -> str | None:
    """The label text when the opening bold run is a run-in label, else ``None``."""
    first = inlines[0]
    if not isinstance(first, dict) or first.get("t") != "Strong":
        return None
    label = " ".join(pandoc_plain(first).split())
    words = label.split()
    if not words or len(words) > _BOLD_LABEL_MAX_WORDS:
        return None
    following = pandoc_plain(inlines[1:2])
    if len(inlines) == 1 or label.endswith(_BOLD_LABEL_RUN_IN) or following.startswith(_BOLD_LABEL_RUN_IN):
        return label
    return None


def _bold_label_environment(label: str) -> str | None:
    """The theorem-like div class a bold label names, if any."""
    words = [word.group(0).casefold() for word in re.finditer(r"[A-Za-z]+", label)]
    named = next((word for word in words if word in _THEOREM_ENVIRONMENTS), None)
    if named is not None:
        return named
    bare = label.rstrip("".join(_BOLD_LABEL_RUN_IN))
    return bare.casefold() if bare.isalpha() else None


def _bold_label_findings(text: str) -> list[RuleFinding]:
    findings: list[RuleFinding] = []
    starts = [line.start for line in _lines(text)] + [len(text)]
    for inlines, start, _, raw_inlines in _labelable_paragraphs(text):
        label = _bold_label(inlines)
        if label is None:
            continue
        position = source_position(raw_inlines[0])
        assert position is not None, "Pandoc must locate the opening Strong inline of a sourced paragraph"
        end = starts[position.end.line - 1] + position.end.column - 1
        environment = _bold_label_environment(label)
        if environment is not None:
            fix = f"a theorem-like fenced div: `::: {{.{environment}}}`"
        elif _NUMBERED_SECTION_TITLE.match(label):
            fix = "a Markdown heading"
        else:
            fix = "a theorem-like fenced div, e.g. `::: {.theorem}`, " + "`::: {.definition}` or `::: {.remark}`"
        findings.append(
            RuleFinding(
                "structure/bold-label",
                "warning",
                f'Bold label "{label}" sets only the typeface and encodes no ' + f"structure. Use {fix}.",
                start,
                end,
                data={"label": label},
            )
        )
    return findings


def _inside_citation(text: str, offset: int) -> bool:
    """Whether ``offset`` lies in a bracketed Pandoc citation such as `[@key, Thm 2]`."""
    line_start = text.rfind("\n", 0, offset) + 1
    opening = text.rfind("[", line_start, offset)
    if opening < 0 or "]" in text[opening:offset]:
        return False
    closing = text.find("]", offset)
    return closing >= 0 and text.find("@", opening, closing) >= 0


def _paragraph_numbered_label(inlines: list[PandocJson]) -> re.Match[str] | None:
    """The hand-numbered label that opens a paragraph, e.g. `Theorem 2.6.`."""
    plain = " ".join(pandoc_plain(inlines).split())
    match = _RUN_IN_NUMBERED_LABEL.match(plain)
    if match is not None:
        return match
    first = inlines[0]
    if isinstance(first, dict) and first.get("t") in {"Strong", "Emph"}:
        return _NUMBERED_LABEL.match(" ".join(pandoc_plain(first).split()))
    return None


def _located_prefix_end(inlines: list[PandocJson], count: int, starts: list[int]) -> int:
    """End of the positioned inline containing a normalized visible-text prefix."""
    prefix = ""

    def visit(item: PandocJson, enclosing: SourceRange | None) -> SourceRange | None:
        nonlocal prefix
        if isinstance(item, list):
            for child in item:
                found = visit(child, enclosing)
                if found is not None:
                    return found
            return None
        if not isinstance(item, dict):
            return None
        plain = pandoc_plain(item)
        if len(" ".join((prefix + plain).split())) < count:
            prefix += plain
            return None
        position = source_position(item) or enclosing
        kind = item.get("t")
        content = item.get("c")
        if isinstance(content, list) and kind not in {"Code", "Math", "RawInline"}:
            children = content[1] if kind in {"Link", "Image", "Span", "Cite"} and len(content) >= 2 else content
            found = visit(children, position)
            if found is not None:
                return found
        assert position is not None, "Pandoc must locate the matched label inline"
        return position

    position = visit(inlines, None)
    assert position is not None, "The matched label must have a source range"
    return starts[position.end.line - 1] + position.end.column - 1


def _manual_numbering_findings(
    text: str,
    protected: bytearray,
    headings: list[tuple[str, int, int]],
    divs: list[tuple[list[tuple[str, str]], tuple[int, int]]],
) -> list[RuleFinding]:
    """Numbers written by hand on headings, labels, div titles and equations.

    Numbering belongs to the renderer: hand numbers drift when items move. Prose
    references to those hand numbers are reported too, since they drift with them.
    """
    findings: list[RuleFinding] = []
    declared: set[tuple[str, str]] = set()

    def report(message: str, start: int, end: int, key: tuple[str, str]) -> None:
        declared.add(key)
        findings.append(RuleFinding("numbering/manual", "error", message, start, end))

    for title, start, end in headings:
        match = _NUMBERED_HEADING.match(title)
        if match is None:
            continue
        number = match.group("number") or match.group("label_number")
        report(
            f'Heading "{title}" is numbered by hand. Delete "{number}": the '
            + "renderer numbers sections. Give the heading an ID, e.g. "
            + "`{#sec:…}`, and cite it with `@sec:…`.",
            start,
            end,
            (_numbering_family(match.group("kind"), "section"), number),
        )

    starts = [line.start for line in _lines(text)] + [len(text)]
    for inlines, paragraph_start, _, raw_inlines in _labelable_paragraphs(text):
        match = _paragraph_numbered_label(inlines)
        if match is None:
            continue
        kind, number = match.group("kind"), match.group("number")
        start = paragraph_start
        end = _located_prefix_end(raw_inlines, match.end("number"), starts)
        environment = _bold_label_environment(kind) or "theorem"
        report(
            f'"{match.group(0)}" is numbered by hand. Delete "{number}" and write '
            + f"the block as a fenced div with an ID, e.g. `::: {{.{environment} "
            + "#…}`. The renderer numbers it, and `@` with the ID cites it.",
            start,
            end,
            (_numbering_family(kind, "item"), number),
        )

    for properties, (start, end) in divs:
        title = next((value for key, value in properties if key == "title"), "")
        match = _NUMBERED_HEADING.match(title + " ")
        if match is None:
            continue
        number = match.group("number") or match.group("label_number")
        report(
            f'Div title "{title}" is numbered by hand. Delete "{number}": the ' + "renderer numbers the div. Give it an ID and cite it with `@` " + "and the ID.",
            start,
            end,
            (_numbering_family(match.group("kind"), "item"), number),
        )

    for region_start, region_end in _math_regions(text):
        for match in _EQUATION_TAG.finditer(text, region_start, region_end):
            report(
                f"`{match.group(0)}` numbers the equation by hand. Delete it, give " + "the equation an ID, e.g. `$$ … $$ {#eq:…}`, and cite it with " + "`@eq:…`.",
                match.start(),
                match.end(),
                ("equation", match.group("number")),
            )

    declarations = SpanIndex((finding.start, finding.end) for finding in findings)
    reference_protected = bytearray(protected)
    for node, start, end in _pandoc_source_spans(text):
        content = node.get("c")
        if node.get("t") not in {"Link", "Image"} or not isinstance(content, list) or len(content) != 3 or not isinstance(content[1], list):
            continue
        positions = [position for inline in content[1] if (position := source_position(inline)) is not None]
        if positions:
            first = positions[0].start
            last = positions[-1].end
            _mark(reference_protected, start, starts[first.line - 1] + first.column - 1)
            _mark(reference_protected, starts[last.line - 1] + last.column - 1, end)
        elif not content[1]:
            _mark(reference_protected, start, end)
    for match in _NUMBERED_REFERENCE.finditer(text):
        family = _numbering_family(match.group("kind"), "section")
        if (
            (family, match.group("number")) not in declared
            or _overlaps(reference_protected, match.start(), match.end())
            or declarations.holds(match.start())
            or _inside_citation(text, match.start())
            or _EXTERNAL_SOURCE.match(text, match.end()) is not None
        ):
            continue
        findings.append(
            RuleFinding(
                "numbering/manual",
                "error",
                f'"{match.group(0)}" cites a hand-numbered item of this document '
                + "by its number. Cite the item's ID with `@` instead; the "
                + "renderer fills in the number.",
                match.start(),
                match.end(),
            )
        )
    return findings


def _yaml_in_body_findings(text: str) -> list[RuleFinding]:
    """Body paragraphs that open with a YAML key: metadata outside the front matter."""
    findings: list[RuleFinding] = []
    for inlines, start, paragraph_end, _ in _labelable_paragraphs(text):
        first = inlines[0]
        if not isinstance(first, dict) or first.get("t") != "Str":
            continue
        key = first.get("c")
        if not isinstance(key, str) or not _YAML_KEY.fullmatch(key):
            continue
        following = inlines[1] if len(inlines) > 1 else None
        if isinstance(following, dict) and following.get("t") not in {
            "Space",
            "SoftBreak",
        }:
            continue
        line_end = text.find("\n", start, paragraph_end)
        end = paragraph_end if line_end < 0 else line_end
        findings.append(
            RuleFinding(
                "structure/yaml-in-body",
                "error",
                f"`{key}` is a YAML key in the document body, where Pandoc reads it as prose. Move it into the front matter between the `---` lines.",
                start,
                end,
            )
        )
    return findings


def _is_file_path(code: str) -> bool:
    """Whether inline code names a file by its path."""
    if "://" in code:
        return False
    suffix = PurePosixPath(PurePosixPath(code).name).suffix
    has_extension = _FILE_EXTENSION.fullmatch(suffix) is not None
    has_space = any(char.isspace() for char in code)
    if _ROOTED_PATH.match(code):
        return has_extension or not has_space
    if has_space:
        return False
    if "/" in code:
        return has_extension
    return _BARE_FILE_NAME.fullmatch(code) is not None and _FILE_TYPES.guess_type(code)[0] is not None


def _file_path_findings(text: str) -> list[RuleFinding]:
    """Inline code that hard-codes a file path instead of referring to the file."""
    findings: list[RuleFinding] = []
    for located, start, end in _located_spans(text):
        content = located.node.get("c")
        if located.node.get("t") != "Code" or "Link" in located.ancestors or any(kind.startswith("Meta") for kind in located.ancestors):
            continue
        if not isinstance(content, list) or len(content) != 2 or not isinstance(content[1], str):
            continue
        code = content[1]
        if not _is_file_path(code):
            continue
        findings.append(
            RuleFinding(
                "link/file-path",
                "warning",
                f"`{code}` hard-codes a file path. Refer to the file in a form "
                "that tools resolve: a cross-reference (`@id`), a wikilink "
                "(`[[Name]]`), or a relative Markdown link.",
                start,
                end,
                data={"path": code},
            )
        )
    return findings


def _reference_format_findings(text: str, protected: bytearray) -> list[RuleFinding]:
    """Cross-reference IDs in positioned inline code or contiguous Pandoc Str nodes."""
    findings: list[RuleFinding] = []

    def report(identifier: str, start: int, end: int) -> None:
        findings.append(
            RuleFinding(
                "link/reference-format",
                "error",
                f'"{identifier}" names a cross-reference ID but does not cite it. Write `@{identifier}`; the renderer links it and fills in the number.',
                start,
                end,
            )
        )

    run: list[tuple[str, int, int]] = []

    def flush() -> None:
        if not run:
            return
        plain = "".join(value for value, _, _ in run)
        for match in _BARE_CROSS_REFERENCE.finditer(plain):
            offset = 0
            start = run[0][1]
            end = run[-1][2]
            for value, first, last in run:
                next_offset = offset + len(value)
                authored = [index for index in range(first, last) if text[index] != "\r"]
                if offset <= match.start() < next_offset:
                    start = authored[match.start() - offset] if len(value) == len(authored) else first
                if offset < match.end() <= next_offset:
                    end = authored[match.end() - offset - 1] + 1 if len(value) == len(authored) else last
                    break
                offset = next_offset
            if not _overlaps(protected, start, end):
                report(match.group(0), start, end)
        run.clear()

    previous_ancestors: tuple[str, ...] = ()
    for located, start, end in _located_spans(text):
        kind = located.node.get("t")
        content = located.node.get("c")
        if any(ancestor in {"Link", "Cite"} or ancestor.startswith("Meta") for ancestor in located.ancestors):
            flush()
            continue
        if kind == "Str" and isinstance(content, str):
            if run and (run[-1][2] > start or text[run[-1][2] : start].strip("\r") or previous_ancestors != located.ancestors):
                flush()
            run.append((content, start, end))
            previous_ancestors = located.ancestors
            continue
        flush()
        if kind == "Code" and isinstance(content, list) and len(content) == 2 and isinstance(content[1], str):
            identifier = content[1].strip()
            if re.fullmatch(_CROSS_REFERENCE_ID, identifier):
                report(identifier, start, end)
    flush()
    return findings


def _pandoc_semantic_findings(
    text: str, nodes: tuple[PlacedNode, ...], lines: list[_Line], fences: list[_Fence], protected: bytearray, source_path: Path | None
) -> list[RuleFinding]:
    """Semantic lint rules over constructs whose existence Pandoc already proved."""
    findings: list[RuleFinding] = []

    line_index = LineIndex(text)
    divs = _fenced_divs(text)
    div_blocks = SpanIndex((start, block_end) for _properties, start, _end, block_end in divs)
    for _properties, start, end, _block_end in divs:
        if not div_blocks.surrounds(start):
            continue
        findings.append(
            RuleFinding(
                "structure/nested-fenced-div",
                "warning",
                f"`{text[start:end].strip()}` is nested inside another fenced div. Move it outside the enclosing div.",
                start,
                end,
            )
        )

    findings.extend(_bold_label_findings(text))
    findings.extend(_yaml_in_body_findings(text))
    findings.extend(_file_path_findings(text))
    findings.extend(_reference_format_findings(text, protected))
    for dropped in dropped_pipe_table_cells(text, pandoc_executable()):
        line = lines[dropped.line - 1]
        findings.append(
            RuleFinding(
                "table/dropped-cells",
                "error",
                dropped.message[0].upper() + dropped.message[1:] + ".",
                line.start,
                line.end,
            )
        )

    headings = _located_headings(text)
    findings.extend(
        _manual_numbering_findings(
            text,
            protected,
            [(title, start, end) for _level, title, start, end in headings],
            [(properties, (start, end)) for properties, start, end, _block_end in divs],
        )
    )
    previous_level: int | None = None
    seen_heading_text: dict[str, int] = {}
    h1_count = 0
    first_h1 = 0
    for level, title, start, end in headings:
        if div_blocks.surrounds(start):
            findings.append(
                RuleFinding(
                    "structure/heading-in-fenced-div",
                    "warning",
                    f'Heading "{title}" is inside a fenced div. To title the div, use '
                    'its `title` attribute, e.g. `::: {.theorem title="…"}`. To start a '
                    "section, move the heading outside the div.",
                    start,
                    end,
                )
            )
        if previous_level is not None and level > previous_level + 1:
            findings.append(
                RuleFinding(
                    "heading/increment",
                    "warning",
                    f'Heading "{title}" jumps from H{previous_level} to H{level}. ' + f"Use H{previous_level + 1}.",
                    start,
                    end,
                )
            )
        previous_level = level
        normalized_title = title.casefold()
        if normalized_title:
            if normalized_title in seen_heading_text:
                earlier = line_index.line(seen_heading_text[normalized_title])
                findings.append(RuleFinding("heading/duplicate", "warning", f'Heading "{title}" repeats the heading on line {earlier}.', start, end))
            else:
                seen_heading_text[normalized_title] = start
        if level == 1:
            h1_count += 1
            if h1_count == 1:
                first_h1 = start
            else:
                findings.append(
                    RuleFinding("heading/multiple-h1", "warning", f'"{title}" is a second level-1 heading; the first is on line ' + f"{line_index.line(first_h1)}.", start, end)
                )
        if title.rstrip().endswith(tuple(_HEADING_PUNCTUATION)):
            findings.append(RuleFinding("style/heading-punctuation", "warning", f'Heading "{title}" ends in punctuation.', start, end))
    if h1_count == 0:
        first = next((line for line in lines if line.text.strip()), lines[0])
        findings.append(
            RuleFinding(
                "style/required-h1",
                "warning",
                "Document contains no level-1 heading.",
                first.start,
                first.end,
            )
        )

    for fence in fences:
        if _fence_language(fence.info) is None:
            findings.append(
                RuleFinding(
                    "code/missing-language",
                    "warning",
                    "Code fence has no language. Name one after the opening " + "marker, e.g. `~~~python`.",
                    fence.opening.start,
                    fence.opening.end,
                )
            )
        for line in fence.content:
            if "\t" not in line.text:
                continue
            column = line.text.index("\t")
            findings.append(
                RuleFinding(
                    "code/hard-tab",
                    "warning",
                    "Hard tab in a fenced code block. Use spaces.",
                    line.start + column,
                    line.start + column + 1,
                )
            )

    seen_ids: dict[str, int] = {}
    all_ids: set[str] = set()
    for placed in nodes:
        attr = _pandoc_node_attr(placed.node)
        if attr is None or not attr[0]:
            continue
        identifier = attr[0]
        all_ids.add(identifier)
        start, end = placed.locate(text, (f"#{identifier}", f'id="{identifier}"', f"id={identifier}"))
        if identifier in seen_ids:
            findings.append(
                RuleFinding("pandoc/duplicate-identifier", "error", f"ID `#{identifier}` is already used on line " + f"{line_index.line(seen_ids[identifier])}.", start, end)
            )
        else:
            seen_ids[identifier] = start

    target_ids: dict[Path, set[str] | None] = {}
    for placed in nodes:
        node = placed.node
        kind = node.get("t")
        if kind not in {"Link", "Image"}:
            continue
        content = node.get("c")
        if not isinstance(content, list) or len(content) != 3:
            continue
        label = " ".join(pandoc_plain(content[1]).split())
        target = content[2]
        if not isinstance(target, list) or len(target) != 2 or not isinstance(target[0], str):
            continue
        destination = target[0]

        attributes = content[0]
        is_wikilink = isinstance(attributes, list) and len(attributes) == 3 and isinstance(attributes[1], list) and "wikilink" in attributes[1]
        start, end = placed.locate(text, (destination, label, "![]" if kind == "Image" and not label else "", "]()" if not destination else ""))

        if kind == "Image" and not label:
            findings.append(
                RuleFinding(
                    "accessibility/image-alt",
                    "warning",
                    f"Image `{destination}` has no alternative text.",
                    start,
                    end,
                )
            )
        if kind == "Link" and destination == "":
            findings.append(
                RuleFinding(
                    "link/empty-destination",
                    "warning",
                    f'Link "{label}" has an empty destination.',
                    start,
                    end,
                )
            )
        if kind == "Link" and label.casefold() in _NON_DESCRIPTIVE_LINK_TEXT:
            findings.append(
                RuleFinding(
                    "link/non-descriptive-text",
                    "warning",
                    f'Link text "{label}" does not say where the link goes.',
                    start,
                    end,
                )
            )
        if kind == "Link" and not is_wikilink and destination.startswith("#"):
            fragment = unquote(destination[1:])
            if fragment and fragment not in all_ids:
                findings.append(
                    RuleFinding(
                        "link/invalid-fragment",
                        "warning",
                        f"This document has no element with ID `#{fragment}`.",
                        start,
                        end,
                    )
                )
        if kind == "Link" and not is_wikilink:
            local_finding = _local_destination_finding(destination, start, end, source_path, target_ids)
            if local_finding is not None:
                findings.append(local_finding)

    return findings


def _fence_language(info: str) -> str | None:
    info = info.strip()
    if not info:
        return None
    if not info.startswith("{"):
        return info.split()[0]
    match = re.search(r"(?:^|\s)\.([A-Za-z0-9_+.-]+)", info.strip("{}"))
    return match.group(1) if match is not None else None


def _is_explicit_local_resource(value: str) -> bool:
    """Whether static existence is meaningful without TeX/Pandoc search paths."""
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return False
    if any(token in value for token in ("$", "{{", "}}", "\\")):
        return False
    path = Path(unquote(parsed.path))
    return value.startswith(("./", "../")) or "/" in value or bool(path.suffix)


def _resolve_local_resource(source_path: Path, value: str) -> Path:
    resource = Path(unquote(urlsplit(value).path))
    return resource if resource.is_absolute() else source_path.parent / resource


def _target_pandoc_ids(path: Path) -> set[str] | None:
    try:
        target_text = record_path(path).read_text()
    except (
        OSError,
        UnicodeError,
    ):
        return None
    parsed = parse_pandoc_for_lint(target_text)
    if parsed.document is None:
        return None
    return _pandoc_identifiers(parsed.document)


def _local_destination_finding(destination: str, start: int, end: int, source_path: Path | None, target_ids: dict[Path, set[str] | None]) -> RuleFinding | None:
    if source_path is None or not destination or destination.startswith("#"):
        return None
    parsed = urlsplit(destination)
    if parsed.scheme or parsed.netloc or not parsed.path:
        return None
    relative = Path(unquote(parsed.path))
    target = relative if relative.is_absolute() else source_path.parent / relative
    if not record_path(target).exists():
        return RuleFinding(
            "link/missing-local-target",
            "warning",
            f"Can't find the linked file `{parsed.path}` relative to this document.",
            start,
            end,
        )
    if not parsed.fragment or not target.is_file():
        return None
    if target.suffix.casefold() not in {".md", ".markdown", ".mdown", ".mkd"}:
        return None
    if target not in target_ids:
        target_ids[target] = _target_pandoc_ids(target)
    identifiers = target_ids[target]
    fragment = unquote(parsed.fragment)
    if identifiers is None or fragment in identifiers:
        return None
    return RuleFinding(
        "link/invalid-fragment",
        "warning",
        f"`{parsed.path}` has no element with ID `#{fragment}`.",
        start,
        end,
    )


def _style_findings(text: str, lines: list[_Line], fences: list[_Fence], protected: bytearray) -> list[RuleFinding]:
    findings: list[RuleFinding] = []
    seen_marker: str | None = None
    for fence in fences:
        if fence.closing is None:
            continue
        marker = fence.marker[0]
        if seen_marker is None:
            seen_marker = marker
        elif marker != seen_marker:
            findings.append(
                RuleFinding(
                    "style/fence-marker", "warning", f"Code fence uses `{marker}`, but earlier fences use " + f"`{seen_marker}`.", fence.opening.start, fence.opening.end
                )
            )
    for match in _BARE_URL.finditer(text):
        url = match.group(0)[: _bare_url_end(match.group(0))]
        end = match.start() + len(url)
        if _overlaps(protected, match.start(), end):
            continue
        fix = Suggestion(f"Use `<{url}>`", f"<{url}>")
        findings.append(RuleFinding("style/bare-url", "warning", f"Bare URL `{url}`. Write it as a link: `<{url}>`.", match.start(), end, suggestions=(fix,), fix=fix))
    markers_by_indent: dict[int, str] = {}
    for line in lines:
        if _overlaps(protected, line.start, line.end):
            continue
        item = _UNORDERED_MARKER.match(line.text)
        if item is None:
            continue
        indent = len(item.group("indent"))
        marker = item.group("marker")
        expected = markers_by_indent.setdefault(indent, marker)
        if marker != expected:
            fix = Suggestion(f"Use `{expected}`", expected)
            findings.append(
                RuleFinding(
                    "style/unordered-list-marker",
                    "warning",
                    f"List item uses `{marker}`, but earlier items at this " + f"indentation use `{expected}`.",
                    line.start + item.start("marker"),
                    line.start + item.end("marker"),
                    suggestions=(fix,),
                    fix=fix,
                )
            )
    for match in _INLINE_HTML.finditer(text):
        if _overlaps(protected, match.start(), match.end()):
            continue
        findings.append(
            RuleFinding("style/no-inline-html", "warning", f"Inline HTML `{match.group(0)}` is not allowed by the configured " + "style.", match.start(), match.end())
        )
    return findings


def _line_length_findings(lines: list[_Line], protected: bytearray, maximum: int) -> list[RuleFinding]:
    return [
        RuleFinding("style/line-length", "warning", f"Line is {len(line.text)} characters; configured maximum is {maximum}.", line.start + maximum, line.end)
        for line in lines
        if len(line.text) > maximum and not _overlaps(protected, line.start, line.end)
    ]


def lint_rule_findings(context: RuleContext) -> list[RuleFinding]:
    """Run the correctness and style rules over the text of `context`."""
    text = context.text
    source_path = context.source_path
    lines = _lines(text)
    frontmatter = _frontmatter(lines)
    fences = _fences(text)
    protected = _build_protected_map(text, frontmatter)
    literal = _build_literal_protected_map(text, frontmatter)

    tikz_fence_findings: list[RuleFinding] = []
    starts = [line.start for line in lines]
    malformed = [fence for node, start, end in _pandoc_source_spans(text) if node.get("t") == "Para" and (fence := _fence_from_span(lines, starts, start, end)) is not None]
    for fence in malformed:
        info = fence.info.strip()
        if info in {"tikz", "tikzcd"}:
            continue
        language: str | None = None
        if info.startswith("{"):
            candidate = _fence_language(info)
            if candidate in {"tikz", "tikzcd"}:
                language = candidate
        else:
            match = re.match(r"^(tikzcd|tikz)(?=$|[\s{#])", info)
            if match is not None:
                language = match.group(1)
        if language is None:
            continue
        tikz_fence_findings.append(
            RuleFinding(
                "tikz/fence-attributes",
                "error",
                f"Use a {language} fence or put its language and metadata in Pandoc attribute braces, such as {{#diagram .{language}}}.",
                fence.opening.start,
                fence.opening.end,
            )
        )

    findings = [
        *tikz_fence_findings,
        *_tikz_environment_findings(text, literal),
        *_display_math_economy_findings(text),
        *_inline_structural_sequence_findings(text),
        *_statement_structure_findings(text, literal),
        *_prose_precision_findings(text, protected),
        *_pandoc_semantic_findings(text, placed_nodes(context), lines, fences, protected, source_path),
        *_pandoc_resource_findings(text, context.pandoc_document, source_path),
        *_mathematical_findings(text),
        *_notation_policy_findings(text),
        *_math_notation_findings(text, protected, fences),
        *_style_findings(text, lines, fences, protected),
    ]

    deduplicated: dict[tuple[str, int, int], RuleFinding] = {}
    for finding in findings:
        deduplicated.setdefault((finding.rule, finding.start, finding.end), finding)
    return sorted(
        deduplicated.values(),
        key=lambda finding: (finding.start, finding.end, finding.rule),
    )


def source_lines(text: str) -> list[_Line]:
    return _lines(text)


def source_frontmatter(lines: list[_Line]) -> _Frontmatter | None:
    return _frontmatter(lines)


def source_fences(text: str) -> list[_Fence]:
    return _fences(text)


def source_protected_map(text: str, frontmatter: _Frontmatter | None) -> bytearray:
    return _build_protected_map(text, frontmatter)


def source_literal_protected_map(text: str, frontmatter: _Frontmatter | None) -> bytearray:
    return _build_literal_protected_map(text, frontmatter)


def pandoc_math_regions(text: str) -> tuple[tuple[int, int], ...]:
    return _math_regions(text)


def pandoc_source_spans(text: str) -> tuple[tuple[dict[str, PandocJson], int, int], ...]:
    return _pandoc_source_spans(text)


def mask_tex_comments(text: str) -> str:
    return _mask_tex_comments(text)


def protected_overlap(
    protected: bytearray,
    start: int,
    end: int,
) -> bool:
    return _overlaps(protected, start, end)


def pandoc_attr(
    value: PandocJson,
) -> tuple[str, list[str], list[tuple[str, str]]] | None:
    return _pandoc_attr(value)


def meta_strings(value: PandocJson) -> list[str]:
    return _meta_strings(value)


def _core_findings(context: RuleContext) -> Mapping[str, list[RuleFinding]]:
    """The findings of every correctness and style rule, made once for the document."""
    key = "flowmark/core-findings"
    cached = context.cache.get(key)
    if isinstance(cached, dict):
        return cast("dict[str, list[RuleFinding]]", cached)
    findings: dict[str, list[RuleFinding]] = {}
    for finding in lint_rule_findings(context):
        findings.setdefault(finding.rule, []).append(finding)
    context.cache[key] = findings
    return findings


def _core_check(rule_name: str) -> RuleCheck:
    def check(context: RuleContext, options: Mapping[str, object], /) -> Iterable[RuleFinding]:
        del options
        return _core_findings(context).get(rule_name, [])

    return check


def _line_length_check(
    context: RuleContext,
    options: Mapping[str, object],
    /,
) -> Iterable[RuleFinding]:
    maximum = options.get("max")
    if not isinstance(maximum, int) or maximum <= 0:
        return []
    lines = _lines(context.text)
    protected = _build_protected_map(context.text, _frontmatter(lines))
    return _line_length_findings(lines, protected, maximum)


_BUILTIN_RULES = (
    LintRule("accessibility/image-alt", "Image has empty alternative text.", check=_core_check("accessibility/image-alt")),
    LintRule("code/hard-tab", "Fenced code block contains a hard tab.", check=_core_check("code/hard-tab")),
    LintRule("code/missing-language", "Fenced code block has no language.", check=_core_check("code/missing-language")),
    LintRule("heading/duplicate", "Heading text duplicates an earlier heading.", check=_core_check("heading/duplicate")),
    LintRule("heading/increment", "Heading level skips one or more levels.", check=_core_check("heading/increment")),
    LintRule("heading/multiple-h1", "Document contains more than one H1.", check=_core_check("heading/multiple-h1")),
    LintRule("link/empty-destination", "Link has an empty destination.", check=_core_check("link/empty-destination")),
    LintRule("link/file-path", "Inline code hard-codes a file path instead of linking the file.", check=_core_check("link/file-path")),
    LintRule("table/dropped-cells", "Pipe table row has text past the table's columns; Pandoc drops it.", RuleLevel.ERROR, _core_check("table/dropped-cells")),
    LintRule("tikz/fence-attributes", "Use Pandoc fence syntax for TikZ attributes.", RuleLevel.ERROR, _core_check("tikz/fence-attributes")),
    LintRule("tikz/environment-wrapper", "Place standalone diagrams outside Markdown math delimiters.", RuleLevel.ERROR, _core_check("tikz/environment-wrapper")),
    LintRule("math/display-economy", "Short inline-safe expressions should not use display math.", check=_core_check("math/display-economy")),
    LintRule(
        "math/structural-sequence-display", "Exact and related structural sequences must use display math.", RuleLevel.ERROR, _core_check("math/structural-sequence-display")
    ),
    LintRule("link/reference-format", "Cross-reference ID is written without `@`.", RuleLevel.ERROR, _core_check("link/reference-format")),
    LintRule("link/invalid-fragment", "Link fragment does not resolve.", check=_core_check("link/invalid-fragment")),
    LintRule("link/missing-local-target", "Linked local file does not exist.", check=_core_check("link/missing-local-target")),
    LintRule("link/non-descriptive-text", "Link text is non-descriptive.", check=_core_check("link/non-descriptive-text")),
    LintRule("math/outside-math-mode", "TeX notation written in prose instead of math.", check=_core_check("math/outside-math-mode")),
    LintRule("math/unicode-symbol", "Unicode math symbol written instead of TeX.", check=_core_check("math/unicode-symbol")),
    LintRule("math/bare-operator", "Operator-like math text is typeset as separate variables.", check=_core_check("math/bare-operator")),
    LintRule("math/subset-notation", "Inclusion notation is written instead of a named morphism.", check=_core_check("math/subset-notation")),
    LintRule("math/set-operation-notation", "Set-operation notation is written instead of a pullback or pushout diagram.", check=_core_check("math/set-operation-notation")),
    LintRule("math/repeated-subscript", "A term has two subscripts in a row, which TeX rejects.", RuleLevel.ERROR, _core_check("math/repeated-subscript")),
    LintRule("math/repeated-superscript", "A term has two superscripts in a row, which TeX rejects.", RuleLevel.ERROR, _core_check("math/repeated-superscript")),
    LintRule("math/unclosed-group", "TeX group is not closed.", RuleLevel.ERROR, _core_check("math/unclosed-group")),
    LintRule("math/unclosed-left", "\\left has no matching \\right.", RuleLevel.ERROR, _core_check("math/unclosed-left")),
    LintRule("math/unmatched-group-close", "TeX group closes without an opening group.", RuleLevel.ERROR, _core_check("math/unmatched-group-close")),
    LintRule("math/unmatched-right", "\\right has no matching \\left.", RuleLevel.ERROR, _core_check("math/unmatched-right")),
    LintRule("numbering/manual", "Number written by hand instead of a label and cross-reference.", RuleLevel.ERROR, _core_check("numbering/manual")),
    LintRule("pandoc/duplicate-identifier", "Pandoc identifier is used more than once.", RuleLevel.ERROR, _core_check("pandoc/duplicate-identifier")),
    LintRule("pandoc/missing-resource", "Pandoc resource does not exist.", check=_core_check("pandoc/missing-resource")),
    LintRule("structure/bold-label", "Bold run-in label imitates a theorem-like environment.", check=_core_check("structure/bold-label")),
    LintRule("structure/yaml-in-body", "YAML key written in the document body instead of the front matter.", RuleLevel.ERROR, _core_check("structure/yaml-in-body")),
    LintRule("structure/heading-in-fenced-div", "Heading is nested inside a fenced div.", check=_core_check("structure/heading-in-fenced-div")),
    LintRule("structure/nested-fenced-div", "Fenced div is nested inside another fenced div.", check=_core_check("structure/nested-fenced-div")),
    LintRule("structure/statement-boundary", "Proof/example structure must not be nested inside a statement block.", check=_core_check("structure/statement-boundary")),
    LintRule("prose/untyped-vague-claim", "Vague vanishing/naturality prose must name its mathematical referent.", check=_core_check("prose/untyped-vague-claim")),
    LintRule("prose/untyped-map-reference", "Adjectival map prose must have a nearby typed arrow.", check=_core_check("prose/untyped-map-reference")),
    LintRule("style/bare-url", "Bare URL violates the selected style.", RuleLevel.OFF, _core_check("style/bare-url")),
    LintRule("style/fence-marker", "Code-fence marker differs from the document convention.", RuleLevel.OFF, _core_check("style/fence-marker")),
    LintRule("style/heading-punctuation", "Heading punctuation violates the selected style.", RuleLevel.OFF, _core_check("style/heading-punctuation")),
    LintRule("style/line-length", "Line exceeds the configured maximum length.", RuleLevel.OFF, _line_length_check),
    LintRule("style/no-inline-html", "Inline HTML is disabled by the selected style.", RuleLevel.OFF, _core_check("style/no-inline-html")),
    LintRule("style/required-h1", "Document must contain an H1.", RuleLevel.OFF, _core_check("style/required-h1")),
    LintRule("style/unordered-list-marker", "Unordered-list marker differs from the document convention.", RuleLevel.OFF, _core_check("style/unordered-list-marker")),
)


def register_builtin_rules(registry: RuleRegistry) -> None:
    """Register Flowmark's built-in named rules."""

    registry.register_many(_BUILTIN_RULES)


__all__ = (
    "RuleFinding",
    "StyleRule",
    "lint_rule_findings",
    "mask_tex_comments",
    "pandoc_attr",
    "pandoc_math_regions",
    "protected_overlap",
    "register_builtin_rules",
    "source_fences",
    "source_frontmatter",
    "source_lines",
    "source_literal_protected_map",
    "source_protected_map",
)
