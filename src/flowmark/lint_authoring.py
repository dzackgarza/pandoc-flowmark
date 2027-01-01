"""Mathematical-authoring lint rules for Pandoc Markdown.

These rules cover TeX inside math and raw TeX (commands, macros, resources),
notation, cross-references, citations and TikZ compiler findings. Data that
only a host environment knows (macro source paths, workspace reference
resolutions, bibliography keys, compiler output) arrives as plain JSON through
``RuleContext.data``; the rule decisions live here.
"""

from __future__ import annotations

import functools
import glob
import json
import os
import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, cast

from rapidfuzz import process
from rapidfuzz.distance import OSA

import flowmark.lint_rules as core
from flowmark.bibliography import bibliography_keys, cited_key
from flowmark.lint_dependencies import record_glob, record_path, record_tree
from flowmark.lint_engine import (
    LintRule,
    RuleCheck,
    RuleContext,
    RuleFinding,
    RuleLevel,
    RuleRegistry,
    Suggestion,
)
from flowmark.pandoc_lint import PandocJson, pandoc_plain, walk_pandoc
from flowmark.pandoc_reader import located_source_nodes, pandoc_executable

_CONTROL_WORD = re.compile(r"(?<!\\)\\([A-Za-z@]+)")
_DECLARATION = re.compile(
    r"\\(?:newcommand|renewcommand|providecommand|DeclareRobustCommand|"
    + r"DeclareMathOperator|DeclarePairedDelimiter(?:X|XPP)?|NewDocumentCommand|"
    + r"RenewDocumentCommand|ProvideDocumentCommand|DeclareDocumentCommand|"
    + r"NewExpandableDocumentCommand|RenewExpandableDocumentCommand|newrobustcmd|"
    + r"renewrobustcmd|providerobustcmd)\*?\s*(?:\{\s*)?\\([A-Za-z@]+)"
    + r"|\\(?:def|gdef|edef|xdef)\s*\\([A-Za-z@]+)"
    + r"|\\let\s*\\([A-Za-z@]+)"
)
_NOTATION_VARIANTS = (
    ("\\epsilon", "\\varepsilon"),
    ("\\phi", "\\varphi"),
    ("\\theta", "\\vartheta"),
    ("\\rho", "\\varrho"),
    ("\\sigma", "\\varsigma"),
    ("\\kappa", "\\varkappa"),
)
_COMMON_SCRIPT_MARKERS = frozenset(
    (
        r"\bullet",
        r"\cdot",
        r"\times",
        "*",
        r"\ast",
        r"\star",
        r"\vee",
        r"\circ",
        r"\dagger",
        r"\ddagger",
    )
)
_SCRIPT_STYLE = re.compile(r"\\(?:scriptscriptstyle|scriptstyle|textstyle|displaystyle)\b")
_SCRIPT_SYMBOL = re.compile(r"\\[A-Za-z]+|[^\w\s\\{}]")
_MANUAL_SEMANTIC_MACROS: tuple[tuple[str, re.Pattern[str], tuple[str, ...]], ...] = (
    (
        r"\signature",
        re.compile(r"(?<![A-Za-z@])(?:\\operatornamesign|\\mathrmsign|\\sign|\\sig|sign)\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (
        r"\spinornorm",
        re.compile(r"(?<![A-Za-z@])(?:\\operatornamesn|\\mathrmsn|\\sn|sn)\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (
        r"\cyclicgroup",
        re.compile(r"(?<![A-Za-z@])C_(?P<a1>[A-Za-z0-9\\^_@]+)"),
        ("a1",),
    ),
    (r"\orthogonalsum", re.compile(r"(?<![A-Za-z@])\\bigperp(?![A-Za-z@])"), ()),
    (
        r"\equalizer",
        re.compile(
            r"(?:\\operatornameEq|Eq)\((?P<a3>[^,()]+),(?P<a4>[^,()]+)\)"
            r"\\longrightarrow(?P<a1>[^,()]+?)\\mathrel\\underset(?P=a4)"
            r"\\overset(?P=a3)\\rightrightarrows(?P<a2>[^,()]+)"
        ),
        ("a1", "a2", "a3", "a4"),
    ),
    (
        r"\coequalizer",
        re.compile(
            r"(?P<a1>[^,()]+?)\\mathrel\\underset(?P<a4>[^,()]+)"
            r"\\overset(?P<a3>[^,()]+)\\rightrightarrows(?P<a2>[^,()]+?)"
            r"\\longrightarrow(?:\\operatornameCoeq|Coeq)\((?P=a3),(?P=a4)\)"
        ),
        ("a1", "a2", "a3", "a4"),
    ),
    (
        r"\perpin",
        re.compile(r"(?P<a2>[^+(),]+?)\^\\perp_(?P<a1>[^+(),]+)"),
        ("a1", "a2"),
    ),
    (
        r"\discriminantkernel",
        re.compile(r"(?:\\Orth|O|\\operatornameO)\^(?:\\mathrm)?discker\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (
        r"\discriminantcokernel",
        re.compile(r"(?:\\Orth|O|\\operatornameO)\^(?:\\mathrm)?disccoker\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (
        r"\spinorkernel",
        re.compile(r"(?:\\Orth|O|\\operatornameO)\^(?:\\mathrm)?snker\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (
        r"\spinorcokernel",
        re.compile(r"(?:\\Orth|O|\\operatornameO)\^(?:\\mathrm)?sncoker\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (
        r"\discriminantspinorkernel",
        re.compile(
            r"(?:\\Orth|O|\\operatornameO)\^(?:\\mathrm)?discker,(?:\\mathrm)?snker"
            r"\((?P<a1>[^()]+)\)"
        ),
        ("a1",),
    ),
    (
        r"\orthogonalreflectiongroup",
        re.compile(r"(?<![A-Za-z@])W\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (
        r"\monodromygroup",
        re.compile(r"(?:\\operatornameMon|Mon)\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (r"\eichlergroup", re.compile(r"(?<![A-Za-z@])E\((?P<a1>[^()]+)\)"), ("a1",)),
    (
        r"\mirandamorrisongroup",
        re.compile(r"(?:\\operatornameMM|MM)\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (
        r"\nikulinobstructiongroup",
        re.compile(r"(?<![A-Za-z@])I\((?P<a1>[^()]+)\)"),
        ("a1",),
    ),
    (r"\genusgroup", re.compile(r"(?<![A-Za-z@])g\((?P<a1>[^()]+)\)"), ("a1",)),
)
_AUTHORIAL_RESIDUE = (
    (re.compile(r"\b(?:TODO|FIXME|XXX)\b"), "unfinished-note", "Unfinished note"),
    (
        re.compile(r"\[\s*citation needed\s*\]", re.IGNORECASE),
        "citation-placeholder",
        "Citation placeholder",
    ),
    (re.compile(r"\bCITE(?:ME)?\b"), "citation-placeholder", "Citation placeholder"),
    (re.compile(r"\?\?\?"), "unresolved-placeholder", "Unresolved placeholder"),
    (re.compile(r"\\todo\b"), "todo-command", "Unfinished note"),
)
_TEX_INPUT = re.compile(r"(?<!\\)(?P<cmd>\\(?:input|include))\s*\{(?P<path>[^{}\n]+)\}")
_TEX_GRAPHICS = re.compile(r"(?<!\\)(?P<cmd>\\includegraphics)(?:\s*\[[^\]\n]*\])?\s*\{(?P<path>[^{}\n]+)\}")
_TEX_GRAPHICSPATH = re.compile(r"(?<!\\)\\graphicspath\s*\{(?P<paths>(?:\s*\{[^{}\n]*\}\s*)+)\}")
_TEX_GRAPHICSPATH_ENTRY = re.compile(r"\{(?P<path>[^{}\n]*)\}")
_GRAPHICS_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".eps")
_MACRO_SOURCE_EXTENSIONS = frozenset({".tex", ".sty", ".cls", ".json"})
_SIMPLE_COMMAND_DEFINITION = re.compile(r"\\(?:newcommand|renewcommand|providecommand|DeclareRobustCommand)\*?" + r"\s*(?:\{\s*)?\\(?P<name>[A-Za-z@]+)\s*\}?\s*")
_OPERATOR_DEFINITION = re.compile(r"\\DeclareMathOperator(?P<star>\*)?\s*\{\s*\\(?P<name>[A-Za-z@]+)\s*\}\s*")
_DEF_DEFINITION = re.compile(r"\\(?:def|gdef|edef|xdef)\s*\\(?P<name>[A-Za-z@]+)\s*")
_PAIRED_DELIMITER_DEFINITION = re.compile(r"\\DeclarePairedDelimiter(?:X|XPP)?\*?\s*(?:\{\s*)?" + r"\\(?P<name>[A-Za-z@]+)\s*\}?\s*")
_TRAILING_ARGUMENT = re.compile(r"#(?P<number>[1-9])$")
_LEADING_ARGUMENT = re.compile(r"^#(?P<number>[1-9])")
_IGNORED_MATCH_CONTROL_WORDS = frozenset({"left", "right"})
_IGNORED_MATCH_CONTROL_SYMBOLS = frozenset({",", "!", ";", ":", " "})
_PACKAGE_DECLARATION = re.compile(r"\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]*\]\s*)?\{(?P<names>[^{}]+)\}")
_DOCUMENT_CLASS_DECLARATION = re.compile(r"\\documentclass\s*(?:\[[^\]]*\]\s*)?\{(?P<name>[^{}]+)\}")
_TABLE_CAPTION_ID = re.compile(r"^[ \t]{0,3}:[ \t]+\S.*?[ \t]+\{#(?P<id>tbl[:\-][^\s{}]+)\}[ \t]*$")
_SIZED_DELIMITER_TOKEN = re.compile(
    r"\\(?P<size>left|right|bigl|bigr|Bigl|Bigr|biggl|biggr|Biggl|Biggr)\s*"
    r"(?P<delimiter>\\lVert|\\rVert|\\lvert|\\rvert|\\\{|\\\}|\(|\)|\[|\]|\|)"
)
_MANUAL_CARDINALITY = re.compile(
    r"(?<![\\|])\|(?P<plain>[^|\n]+?)\|(?!\|)"
    r"|\\lvert\s*(?P<lvert>[^\n]+?)\s*\\rvert"
)
_UPPER_GREEK = "Gamma|Delta|Theta|Lambda|Xi|Pi|Sigma|Upsilon|Phi|Psi|Omega"
_HOUSE_DELIMITER_NAMES: Mapping[tuple[str, str], tuple[str, ...]] = {
    ("(", ")"): (r"\qty", r"\pqty"),
    ("[", "]"): (r"\bqty",),
    (r"\lvert", r"\rvert"): (r"\abs", r"\vqty"),
    (r"\lVert", r"\rVert"): (r"\norm",),
    (r"\{", r"\}"): (r"\cqty",),
}


@dataclass(frozen=True)
class _TexstudioPackage:
    commands: tuple[str, ...]
    includes: tuple[str, ...]


@dataclass(frozen=True)
class _TexstudioIndex:
    packages: Mapping[str, _TexstudioPackage]
    core: tuple[str, ...]
    core_commands: frozenset[str]


@dataclass(frozen=True)
class _TexstudioVocabulary:
    commands: frozenset[str]
    packages: frozenset[str]


_TEXSTUDIO_INDEX_PATH = Path(__file__).with_name("data") / "texstudio-command-index.json"


def _load_texstudio_index() -> _TexstudioIndex:
    path = _TEXSTUDIO_INDEX_PATH
    raw = cast(object, json.loads(record_path(path).read_text()))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid TeXstudio command index: {path}")
    root = cast(dict[str, object], raw)
    packages_value = root.get("packages")
    core_value = root.get("core")
    if not isinstance(packages_value, dict) or not isinstance(core_value, list):
        raise ValueError(f"Invalid TeXstudio command index: {path}")
    packages_raw = cast(dict[str, object], packages_value)
    core_raw = cast(list[object], core_value)

    def strings(value: object) -> tuple[str, ...]:
        if isinstance(value, list):
            items = cast(list[object], value)
            return tuple(item for item in items if isinstance(item, str))
        return ()

    packages: dict[str, _TexstudioPackage] = {}
    for raw_name, raw_entry in packages_raw.items():
        if not isinstance(raw_entry, dict):
            continue
        entry = cast(dict[str, object], raw_entry)
        commands = tuple(sorted(strings(entry.get("commands"))))
        includes = strings(entry.get("includes"))
        packages[raw_name] = _TexstudioPackage(commands, includes)

    core = tuple(item for item in core_raw if isinstance(item, str))
    core_commands, _active = _texstudio_package_closure(packages, core)
    return _TexstudioIndex(packages, core, frozenset(core_commands))


def _texstudio_package_closure(
    packages: Mapping[str, _TexstudioPackage],
    roots: Iterable[str],
) -> tuple[set[str], set[str]]:
    commands: set[str] = set()
    active: set[str] = set()
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name in active:
            continue
        package = packages.get(name)
        if package is None:
            continue
        active.add(name)
        commands.update(package.commands)
        pending.extend(package.includes)
    return commands, active


_TEXSTUDIO_INDEX = _load_texstudio_index()
_TEXSTUDIO_PROVIDER_CACHE: dict[str, tuple[str, ...]] = {}


@dataclass(frozen=True)
class _MacroInventory:
    commands: frozenset[str]
    definitions: tuple[_MacroDefinition, ...]


@dataclass(frozen=True)
class _MacroDefinition:
    name: str
    replacement: str
    argument_count: int
    optional_first_argument: bool = False


@dataclass(frozen=True)
class _NormalizedTex:
    text: str
    positions: tuple[int, ...]


@dataclass(frozen=True)
class _MacroMatcher:
    """How one macro body is looked for in a document.

    ``pattern`` matches a body whose arguments are delimited by fixed text on
    both sides. Otherwise ``edge`` matches the fixed text of a body whose only
    argument sits at one end, which normalization cannot delimit, and
    ``argument_at_start`` says whether the argument precedes that text or
    follows it. At most one of the two is set. ``fixed`` holds the fixed texts
    of the body: a math region without one of them holds no occurrence.
    """

    definition: _MacroDefinition
    pattern: re.Pattern[str] | None
    edge: re.Pattern[str] | None
    argument_at_start: bool
    fixed: tuple[str, ...]


_GRAM_LENGTH = 3


def _grams(text: str) -> frozenset[str]:
    """Every run of `_GRAM_LENGTH` characters in `text`; a shorter text is its own gram."""
    return frozenset(text[index : index + _GRAM_LENGTH] for index in range(max(1, len(text) - _GRAM_LENGTH + 1)))


class _MacroMatcherIndex:
    """The macros whose body can occur in a text, found from the text itself.

    A trigram index, as in Google Code Search (Cox, "Regular Expression Matching
    with a Trigram Index"): each matcher stands under one gram of its longest fixed
    text, the one that the fewest matchers share, and a text asks only for the grams
    that it holds. So a math region costs its own length and the macros that it can
    contain, not the size of the author's macro collection.
    """

    def __init__(self, matchers: Iterable[_MacroMatcher]) -> None:
        self._matchers: tuple[_MacroMatcher, ...] = tuple(matcher for matcher in matchers if matcher.fixed)
        choices = [_grams(max(matcher.fixed, key=len)) for matcher in self._matchers]
        shared = Counter(gram for grams in choices for gram in grams)
        self._by_gram: dict[str, list[int]] = {}
        for position, grams in enumerate(choices):
            gram = min(grams, key=lambda item: (-len(item), shared[item], item))
            self._by_gram.setdefault(gram, []).append(position)
        self._lengths: tuple[int, ...] = tuple(sorted({len(gram) for gram in self._by_gram}))

    def candidates(self, text: str) -> list[_MacroMatcher]:
        """The matchers whose fixed texts all occur in `text`, in the order they were given."""
        held = {text[index : index + length] for length in self._lengths for index in range(len(text) - length + 1)}
        named = [self._matchers[position] for position in sorted(position for gram in held for position in self._by_gram.get(gram, ()))]
        return [matcher for matcher in named if all(part in text for part in matcher.fixed)]


def _section(context: RuleContext, name: str) -> Mapping[str, object]:
    value = context.data.get(name)
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def _tex(context: RuleContext) -> Mapping[str, object]:
    return _section(context, "tex")


def _references(context: RuleContext) -> Mapping[str, object]:
    return _section(context, "references")


def _wikilinks(context: RuleContext) -> Mapping[str, object]:
    return _section(context, "wikilinks")


def _compiler(context: RuleContext) -> Mapping[str, object]:
    return _section(context, "compiler")


def _strings(value: object) -> list[str]:
    if isinstance(value, Sequence) and not isinstance(value, str):
        return [str(item) for item in value]
    return []


def _mapping(value: object) -> Mapping[str, object]:
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def _package_names_from_tex(source: str) -> tuple[set[str], set[str]]:
    visible = core.mask_tex_comments(source)
    packages: set[str] = set()
    classes: set[str] = set()
    for match in _PACKAGE_DECLARATION.finditer(visible):
        packages.update(name.strip() for name in match.group("names").split(",") if name.strip())
    for match in _DOCUMENT_CLASS_DECLARATION.finditer(visible):
        name = match.group("name").strip()
        if name:
            classes.add(name)
    return packages, classes


def _raw_tex_fragments(context: RuleContext) -> Iterable[str]:
    for placed in core.placed_nodes(context):
        if placed.node.get("t") in {"RawInline", "RawBlock"}:
            yield str(cast(list[PandocJson], placed.node["c"])[1])


_HEADER_INCLUDES_KEY = re.compile(r"^header-includes[ \t]*:", re.MULTILINE)
_TEX_CONTROL_WORD = re.compile(r"\\[A-Za-z@]")


def _header_includes_text(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    """Report `header-includes` entries that Pandoc read as Markdown text.

    Pandoc reads each metadata value as Markdown, so `\\usepackage{x}` is an
    escaped backslash and a Str, not a RawInline: the LaTeX writer escapes it
    and the preamble loads nothing.

    Pandoc reads a YAML metadata block anywhere in the document; a key in
    flow style has no line of its own, so the finding then marks the start.

    The source spelling that Pandoc unescapes to the entry. When the
    source is spelled another way (a YAML-escaped string), the finding
    marks the key and offers no edit.
    """

    meta = context.pandoc_document.get("meta")
    if not isinstance(meta, dict):
        return []
    value = meta.get("header-includes")
    if value is None:
        return []
    entries = [pandoc_plain(node) for node in walk_pandoc(value) if node.get("t") in {"Para", "Plain", "MetaInlines"} and _has_tex_text(node.get("c"))]
    key = _HEADER_INCLUDES_KEY.search(context.text)
    key_start, key_end = (key.start(), key.end()) if key is not None else (0, 0)
    findings: list[RuleFinding] = []
    for entry in entries:
        message = (
            f"`header-includes` holds `{entry}` as text, not TeX: Pandoc reads metadata "
            + "as Markdown, where `\\\\` is an escaped backslash, so the LaTeX preamble "
            + "gets the escaped text and loads nothing. Write the TeX with single backslashes."
        )
        escaped = re.compile(r"(?<!\\)" + re.escape(entry.replace("\\", "\\\\")))
        source = escaped.search(context.text, key_end)
        if source is None:
            findings.append(
                RuleFinding(
                    "tex/header-includes-text",
                    "error",
                    message,
                    key_start,
                    key_end,
                    data={"entry": entry},
                )
            )
            continue
        fix = Suggestion("Write the TeX with single backslashes", entry)
        findings.append(
            RuleFinding(
                "tex/header-includes-text",
                "error",
                message,
                source.start(),
                source.end(),
                suggestions=(fix,),
                fix=fix,
                data={"entry": entry},
            )
        )
    return findings


def _has_tex_text(inlines: PandocJson) -> bool:
    for node in walk_pandoc(inlines):
        content = node.get("c")
        if node.get("t") == "Str" and isinstance(content, str) and _TEX_CONTROL_WORD.search(content):
            return True
    return False


def _texstudio_vocabulary(
    context: RuleContext,
    data: Mapping[str, object],
) -> tuple[frozenset[str], frozenset[str]]:
    cached = context.cache.get("authoring/texstudio-vocabulary")
    if isinstance(cached, _TexstudioVocabulary):
        return cached.commands, cached.packages

    package_roots, class_roots = _context_texstudio_roots(data, context.source_path)
    for fragment in _raw_tex_fragments(context):
        packages, classes = _package_names_from_tex(fragment)
        package_roots.update(packages)
        class_roots.update(classes)

    package_commands, active_packages = _texstudio_package_closure(
        _TEXSTUDIO_INDEX.packages,
        _texstudio_roots(package_roots, class_roots),
    )
    result = _TexstudioVocabulary(
        frozenset(_TEXSTUDIO_INDEX.core_commands | package_commands),
        frozenset(set(_TEXSTUDIO_INDEX.core) | active_packages),
    )
    context.cache["authoring/texstudio-vocabulary"] = result
    return result.commands, result.packages


def _context_texstudio_roots(
    data: Mapping[str, object],
    source_path: Path | None,
) -> tuple[set[str], set[str]]:
    """The packages and classes that the `tex` context loads for every document."""

    record_path(_TEXSTUDIO_INDEX_PATH)
    package_roots = set(_strings(data.get("packages")))
    class_roots = set(_strings(data.get("classes")))
    for path in _macro_source_files(source_path, data):
        if path.suffix.casefold() not in {".tex", ".sty", ".cls"}:
            continue
        try:
            packages, classes = _package_names_from_tex(record_path(path).read_text())
        except OSError as error:
            raise ValueError(f"Cannot read macro source {path}: {error}") from error
        package_roots.update(packages)
        class_roots.update(classes)
    return package_roots, class_roots


def _texstudio_roots(package_roots: Iterable[str], class_roots: Iterable[str]) -> set[str]:
    """The index entries of loaded packages and classes: a class is `class-<name>` when the index has it."""

    roots = set(package_roots)
    for name in class_roots:
        class_name = f"class-{name}"
        roots.add(class_name if class_name in _TEXSTUDIO_INDEX.packages else name)
    return roots


@dataclass(frozen=True)
class TexContextVocabulary:
    """The TeXstudio command index and the packages that a `tex` context activates.

    ``packages`` holds the core entries of the index and the closure of the
    context packages, the context classes and the packages that the macro
    sources load. A document adds the packages that its raw TeX loads, and the
    closure of those over the ``includes`` of the index.
    """

    index: Path
    packages: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        """The stable JSON representation that editors read."""
        return {"version": 1, "index": str(self.index), "packages": list(self.packages)}


def tex_context_vocabulary(
    data: Mapping[str, object],
    source_path: Path | None,
) -> TexContextVocabulary:
    """The vocabulary that `tex/unknown-command` uses before it reads a document.

    ``data`` is the `tex` section of the lint context; ``source_path`` resolves
    a relative macro source as in a lint of that path.
    """

    package_roots, class_roots = _context_texstudio_roots(data, source_path)
    _commands, active = _texstudio_package_closure(
        _TEXSTUDIO_INDEX.packages,
        _texstudio_roots(package_roots, class_roots),
    )
    return TexContextVocabulary(
        _TEXSTUDIO_INDEX_PATH,
        tuple(sorted(set(_TEXSTUDIO_INDEX.core) | active)),
    )


def _texstudio_command_providers(command: str) -> tuple[str, ...]:
    cached = _TEXSTUDIO_PROVIDER_CACHE.get(command)
    if cached is not None:
        return cached
    providers: list[str] = []
    for name, package in _TEXSTUDIO_INDEX.packages.items():
        index = bisect_left(package.commands, command)
        if index < len(package.commands) and package.commands[index] == command:
            providers.append(name)
    result = tuple(sorted(providers))
    _TEXSTUDIO_PROVIDER_CACHE[command] = result
    return result


def _normalize_command_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name:
        return None
    if not name.startswith("\\"):
        name = "\\" + name
    return name if re.fullmatch(r"\\[A-Za-z@]+", name) is not None else None


def _balanced_group(source: str, start: int) -> tuple[str, int] | None:
    if start >= len(source) or source[start] != "{":
        return None
    depth = 0
    index = start
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start + 1 : index], index + 1
        index += 1
    return None


def _skip_space(source: str, start: int) -> int:
    index = start
    while index < len(source) and source[index].isspace():
        index += 1
    return index


def _bracket_group(source: str, start: int) -> tuple[str, int] | None:
    if start >= len(source) or source[start] != "[":
        return None
    depth = 0
    index = start
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return source[start + 1 : index], index + 1
        index += 1
    return None


def _inferred_argument_count(replacement: str) -> int:
    indices = [int(match.group(1)) for match in re.finditer(r"#([1-9])", replacement)]
    return max(indices, default=0)


def _tex_macro_definitions(source: str) -> tuple[set[str], list[_MacroDefinition]]:
    visible = core.mask_tex_comments(source)
    commands: set[str] = set()
    definitions: list[_MacroDefinition] = []
    for match in _DECLARATION.finditer(visible):
        name = match.group(1) or match.group(2) or match.group(3)
        if name:
            commands.add("\\" + name)

    for match in _SIMPLE_COMMAND_DEFINITION.finditer(visible):
        name = "\\" + match.group("name")
        cursor = _skip_space(visible, match.end())
        argument_count = 0
        optional_first_argument = False
        option = _bracket_group(visible, cursor)
        if option is not None and option[0].strip().isdigit():
            argument_count = int(option[0].strip())
            cursor = _skip_space(visible, option[1])
            default = _bracket_group(visible, cursor)
            if default is not None:
                optional_first_argument = True
                cursor = _skip_space(visible, default[1])
        if cursor >= len(visible) or visible[cursor] != "{":
            continue
        group = _balanced_group(visible, cursor)
        if group is not None:
            _masked_body, end = group
            replacement = source[cursor + 1 : end - 1].strip()
            definitions.append(
                _MacroDefinition(
                    name,
                    replacement,
                    max(argument_count, _inferred_argument_count(replacement)),
                    optional_first_argument,
                )
            )

    for match in _OPERATOR_DEFINITION.finditer(visible):
        name = "\\" + match.group("name")
        cursor = match.end()
        if cursor >= len(visible) or visible[cursor] != "{":
            continue
        group = _balanced_group(visible, cursor)
        if group is None:
            continue
        _masked_body, end = group
        body = source[cursor + 1 : end - 1].strip()
        operator = "\\operatorname*" if match.group("star") else "\\operatorname"
        definitions.append(_MacroDefinition(name, f"{operator}{{{body}}}", 0))

    for match in _DEF_DEFINITION.finditer(visible):
        name = "\\" + match.group("name")
        cursor = match.end()
        body_start = visible.find("{", cursor)
        if body_start < 0:
            continue
        parameter_text = visible[cursor:body_start]
        if "##" in parameter_text:
            commands.discard(name)
            continue
        group = _balanced_group(visible, body_start)
        if group is not None:
            _masked_body, end = group
            replacement = source[body_start + 1 : end - 1].strip()
            parameter_count = max(
                (int(parameter.group(1)) for parameter in re.finditer(r"#([1-9])", parameter_text)),
                default=0,
            )
            definitions.append(
                _MacroDefinition(
                    name,
                    replacement,
                    max(parameter_count, _inferred_argument_count(replacement)),
                )
            )

    for match in _PAIRED_DELIMITER_DEFINITION.finditer(visible):
        name = "\\" + match.group("name")
        cursor = _skip_space(visible, match.end())
        left = _balanced_group(visible, cursor)
        if left is None:
            continue
        cursor = _skip_space(visible, left[1])
        right = _balanced_group(visible, cursor)
        if right is None:
            continue
        left_body = left[0]
        right_body = right[0]
        definitions.append(_MacroDefinition(name, f"{left_body}#1{right_body}", 1))

    return commands, definitions


def _json_macro_mapping(value: object) -> Mapping[str, object]:
    root = _mapping(value)
    tex = _mapping(root.get("tex"))
    tex_macros = _mapping(tex.get("macros"))
    if tex_macros:
        return tex_macros
    macros = _mapping(root.get("macros"))
    return macros if macros else root


def _macro_definition(name: str, value: object) -> _MacroDefinition | None:
    replacement: str | None = None
    argument_count = 0
    if isinstance(value, str):
        replacement = value.strip()
    if isinstance(value, Sequence) and not isinstance(value, str) and value:
        first = value[0]
        replacement = first.strip() if isinstance(first, str) else None
        if len(value) > 1 and isinstance(value[1], int):
            argument_count = value[1]
    mapping = _mapping(value)
    mapped_replacement = mapping.get("replacement")
    if isinstance(mapped_replacement, str):
        replacement = mapped_replacement.strip()
    mapped_count = mapping.get("argumentCount")
    if isinstance(mapped_count, int):
        argument_count = mapped_count
    optional_first_argument = mapping.get("optionalFirstArgument") is True
    if not replacement:
        return None
    return _MacroDefinition(
        name,
        replacement,
        max(argument_count, _inferred_argument_count(replacement)),
        optional_first_argument,
    )


def _macro_source_base(source_path: Path | None, data: Mapping[str, object]) -> Path:
    default = source_path.parent if source_path is not None else Path.cwd()
    raw = data.get("macro_base")
    if not isinstance(raw, str) or not raw.strip():
        return default
    expanded = Path(os.path.expandvars(raw)).expanduser()
    return expanded.resolve() if expanded.is_absolute() else (default / expanded).resolve()


def _macro_source_files(source_path: Path | None, data: Mapping[str, object]) -> list[Path]:
    base = _macro_source_base(source_path, data)
    resolved: dict[str, Path] = {}
    for spec in _strings(data.get("macro_sources")):
        expanded = os.path.expandvars(os.path.expanduser(spec))
        candidate = Path(expanded)
        if not candidate.is_absolute():
            candidate = base / candidate

        matches: list[Path]
        if any(char in str(candidate) for char in "*?["):
            matches = [Path(item) for item in glob.glob(str(record_glob(candidate)), recursive=True)]
        elif record_path(candidate).exists():
            matches = [candidate]
        else:
            raise ValueError(f"Macro source does not exist: {spec}")

        for match in matches:
            if record_path(match).is_dir():
                for file_path in sorted(record_tree(match).rglob("*")):
                    if record_path(file_path).is_file() and file_path.suffix.casefold() in _MACRO_SOURCE_EXTENSIONS:
                        resolved[str(file_path.resolve())] = file_path.resolve()
            elif record_path(match).is_file() and match.suffix.casefold() in _MACRO_SOURCE_EXTENSIONS:
                resolved[str(match.resolve())] = match.resolve()

    return [resolved[key] for key in sorted(resolved)]


def _macro_aliases(context: RuleContext) -> Mapping[str, tuple[str, ...]]:
    """Retired command names and their canonical macros, from ``tex.macro_aliases``.

    Each file is a JSON object that maps a name to a canonical name, or to a
    list of canonical names when the old name had more than one meaning
    (pandoc-config ``styles/shortcuts.json``). Names have no backslash.
    """

    cached = context.cache.get("authoring/macro-aliases")
    if isinstance(cached, Mapping):
        return cast(Mapping[str, tuple[str, ...]], cached)
    data = _tex(context)
    base = _macro_source_base(context.source_path, data)
    aliases: dict[str, tuple[str, ...]] = {}
    for spec in _strings(data.get("macro_aliases")):
        path = Path(os.path.expandvars(os.path.expanduser(spec)))
        if not path.is_absolute():
            path = base / path
        try:
            value = cast(object, json.loads(record_path(path).read_text()))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"Cannot read macro aliases {path}: {error}") from error
        for alias, canonical in _mapping(value).items():
            names = [canonical] if isinstance(canonical, str) else _strings(canonical)
            if not names:
                raise ValueError(f"Macro alias `{alias}` in {path} names no canonical macro")
            aliases["\\" + alias] = tuple("\\" + name for name in names)
    context.cache["authoring/macro-aliases"] = aliases
    return aliases


def _macro_inventory(
    context: RuleContext,
) -> tuple[frozenset[str], tuple[_MacroDefinition, ...]]:
    cached = context.cache.get("authoring/macro-inventory")
    if isinstance(cached, _MacroInventory):
        return cached.commands, cached.definitions

    data = _tex(context)
    texstudio_commands, _active_packages = _texstudio_vocabulary(context, data)
    commands = set(texstudio_commands)
    definitions: dict[str, _MacroDefinition] = {}

    for raw in _strings(data.get("known_commands")):
        name = _normalize_command_name(raw)
        if name is not None:
            commands.add(name)

    direct_macros = _mapping(data.get("macros"))
    for raw_name, definition in direct_macros.items():
        name = _normalize_command_name(raw_name)
        if name is None:
            continue
        commands.add(name)
        macro = _macro_definition(name, definition)
        if macro is not None:
            definitions[name] = macro

    for path in _macro_source_files(context.source_path, data):
        if path.suffix.casefold() == ".json":
            try:
                value = cast(object, json.loads(record_path(path).read_text()))
            except (OSError, json.JSONDecodeError) as error:
                raise ValueError(f"Cannot read macro source {path}: {error}") from error
            for raw_name, definition in _json_macro_mapping(value).items():
                name = _normalize_command_name(raw_name)
                if name is None:
                    continue
                commands.add(name)
                macro = _macro_definition(name, definition)
                if macro is not None:
                    definitions[name] = macro
            continue

        try:
            source = record_path(path).read_text()
        except OSError as error:
            raise ValueError(f"Cannot read macro source {path}: {error}") from error
        file_commands, file_definitions = _tex_macro_definitions(source)
        commands.update(file_commands)
        for definition in file_definitions:
            definitions[definition.name] = definition

    commands.update(_local_macro_names(context))
    result = _MacroInventory(
        frozenset(commands),
        tuple(definitions[name] for name in sorted(definitions)),
    )
    context.cache["authoring/macro-inventory"] = result
    return result.commands, result.definitions


def _normalize_tex_for_macro_match(source: str) -> _NormalizedTex:
    chars: list[str] = []
    positions: list[int] = []
    index = 0
    while index < len(source):
        char = source[index]
        if char.isspace() or char in {"~", "{", "}"}:
            index += 1
            continue
        if char != "\\":
            chars.append(char)
            positions.append(index)
            index += 1
            continue

        if index + 1 >= len(source):
            chars.append(char)
            positions.append(index)
            index += 1
            continue

        next_char = source[index + 1]
        if next_char.isalpha() or next_char == "@":
            end = index + 2
            while end < len(source) and (source[end].isalpha() or source[end] == "@"):
                end += 1
            word = source[index + 1 : end]
            if word in _IGNORED_MATCH_CONTROL_WORDS:
                index = end
                continue
            for offset in range(index, end):
                chars.append(source[offset])
                positions.append(offset)
            index = end
            continue

        if next_char in _IGNORED_MATCH_CONTROL_SYMBOLS:
            index += 2
            continue
        chars.extend(("\\", next_char))
        positions.extend((index, index + 1))
        index += 2

    return _NormalizedTex("".join(chars), tuple(positions))


def _macro_pattern(definition: _MacroDefinition) -> re.Pattern[str] | None:
    """Normalization drops braces, so an argument at either end of the body has
    no delimiter and its extent in the document is unknowable.
    """
    normalized = _normalize_tex_for_macro_match(definition.replacement).text
    if re.match(r"#[1-9]", normalized) or re.search(r"#[1-9]$", normalized):
        return None
    placeholders = list(re.finditer(r"#([1-9])", normalized))
    fixed = re.sub(r"#([1-9])", "", normalized)
    if len(fixed) < 4:
        return None

    parts: list[str] = []
    cursor = 0
    seen: set[int] = set()
    for placeholder in placeholders:
        parts.append(re.escape(normalized[cursor : placeholder.start()]))
        number = int(placeholder.group(1))
        if number in seen:
            parts.append(f"(?P=a{number})")
        else:
            parts.append(f"(?P<a{number}>.+?)")
            seen.add(number)
        cursor = placeholder.end()
    parts.append(re.escape(normalized[cursor:]))
    pattern = "".join(parts)
    if not pattern:
        return None
    return re.compile(pattern)


def _macro_invocation(definition: _MacroDefinition) -> str:
    return definition.name + "{…}" * definition.argument_count


def _strip_outer_braces(value: str) -> str:
    result = value.strip()
    while result.startswith("{"):
        group = _balanced_group(result, 0)
        if group is None or group[1] != len(result):
            break
        result = group[0].strip()
    return result


def _delimiter_signature(definition: _MacroDefinition) -> tuple[str, str] | None:
    if definition.argument_count != 1:
        return None
    normalized = _strip_outer_braces(definition.replacement)
    normalized = re.sub(r"\s+", "", normalized)
    normalized = re.sub(
        r"\\(?:left|right|bigl|bigr|Bigl|Bigr|biggl|biggr|Biggl|Biggr)",
        "",
        normalized,
    )
    previous = ""
    while previous != normalized:
        previous = normalized
        normalized = normalized.replace("{#1}", "#1")
        normalized = _strip_outer_braces(normalized)
    for opening, closing in (
        ("(", ")"),
        ("[", "]"),
        (r"\lvert", r"\rvert"),
        (r"\lVert", r"\rVert"),
        (r"\{", r"\}"),
        ("|", "|"),
    ):
        if normalized == opening + "#1" + closing:
            return opening, closing
    return None


def _delimiter_macro_candidates(
    definitions: Iterable[_MacroDefinition],
) -> dict[tuple[str, str], tuple[_MacroDefinition, ...]]:
    grouped: dict[tuple[str, str], list[_MacroDefinition]] = {}
    for definition in definitions:
        signature = _delimiter_signature(definition)
        if signature is not None and signature in _HOUSE_DELIMITER_NAMES and definition.name in _HOUSE_DELIMITER_NAMES[signature]:
            grouped.setdefault(signature, []).append(definition)
    return {signature: tuple(sorted(items, key=lambda item: item.name)) for signature, items in grouped.items()}


def _opening_delimiter_key(delimiter: str) -> tuple[str, str] | None:
    return {
        "(": ("(", ")"),
        "[": ("[", "]"),
        "|": (r"\lvert", r"\rvert"),
        r"\lvert": (r"\lvert", r"\rvert"),
        r"\lVert": (r"\lVert", r"\rVert"),
        r"\{": (r"\{", r"\}"),
    }.get(delimiter)


def _closing_delimiter_key(delimiter: str) -> tuple[str, str] | None:
    return {
        ")": ("(", ")"),
        "]": ("[", "]"),
        "|": (r"\lvert", r"\rvert"),
        r"\rvert": (r"\lvert", r"\rvert"),
        r"\rVert": (r"\lVert", r"\rVert"),
        r"\}": (r"\{", r"\}"),
    }.get(delimiter)


def _house_delimiter_macros(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    _known, definitions = _macro_inventory(context)
    candidates = _delimiter_macro_candidates(definitions)
    if not candidates:
        return []
    opening_sizes = {
        "left": "left",
        "bigl": "big",
        "Bigl": "Big",
        "biggl": "bigg",
        "Biggl": "Bigg",
    }
    closing_sizes = {
        "right": "left",
        "bigr": "big",
        "Bigr": "Big",
        "biggr": "bigg",
        "Biggr": "Bigg",
    }
    findings: list[RuleFinding] = []
    for region_start, region_end in cast(list[tuple[int, int]], _source_analysis(context)["math"]):
        source = context.text[region_start:region_end]
        stack: list[tuple[str, tuple[str, str], re.Match[str]]] = []
        for token in _SIZED_DELIMITER_TOKEN.finditer(source):
            size = token.group("size")
            delimiter = token.group("delimiter")
            if size in opening_sizes:
                pair = _opening_delimiter_key(delimiter)
                if pair is not None:
                    stack.append((opening_sizes[size], pair, token))
                continue
            if size not in closing_sizes or not stack:
                continue
            pair = _closing_delimiter_key(delimiter)
            family, opening_pair, opening_token = stack[-1]
            if pair is None or pair != opening_pair or closing_sizes[size] != family:
                continue
            stack.pop()
            macros = candidates.get(pair, ())
            if not macros:
                continue
            argument = source[opening_token.end() : token.start()].strip()
            if not argument:
                continue
            suggestions = tuple(
                Suggestion(
                    f"Use `{definition.name}`",
                    f"{definition.name}{{{argument}}}",
                )
                for definition in macros
            )
            fix = suggestions[0] if len(suggestions) == 1 else None
            names = _joined([f"`{item.name}`" for item in macros], "or")
            findings.append(
                RuleFinding(
                    "math/house-delimiter-macro",
                    "warning",
                    f"Manual sized delimiters duplicate the house macro {names}.",
                    region_start + opening_token.start(),
                    region_start + token.end(),
                    suggestions=suggestions,
                    fix=fix,
                )
            )
    return findings


def _parenthesized_group(source: str, start: int) -> tuple[str, int] | None:
    if start >= len(source) or source[start] != "(":
        return None
    depth = 0
    index = start
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return source[start + 1 : index], index + 1
        index += 1
    return None


def _semantic_macro_arity(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    _known, definitions = _macro_inventory(context)
    by_name = {definition.name: definition for definition in definitions}
    findings: list[RuleFinding] = []
    for region_start, region_end in cast(list[tuple[int, int]], _source_analysis(context)["math"]):
        source = context.text[region_start:region_end]
        for match in _CONTROL_WORD.finditer(source):
            command = "\\" + match.group(1)
            definition = by_name.get(command)
            if definition is None:
                continue
            required = definition.argument_count - int(definition.optional_first_argument)
            if required <= 0:
                continue
            cursor = _skip_space(source, match.end())
            rendered = source[match.start() : match.end()]
            if definition.optional_first_argument:
                optional = _bracket_group(source, cursor)
                if optional is not None:
                    rendered += source[cursor : optional[1]]
                    cursor = _skip_space(source, optional[1])
            malformed = False
            suggestion_possible = True
            for _index in range(required):
                cursor = _skip_space(source, cursor)
                if cursor < len(source) and source[cursor] == "{":
                    group = _balanced_group(source, cursor)
                    if group is None:
                        malformed = True
                        suggestion_possible = False
                        break
                    rendered += source[cursor : group[1]]
                    cursor = group[1]
                    continue
                malformed = True
                if required == 1 and cursor < len(source) and source[cursor] == "(":
                    group = _parenthesized_group(source, cursor)
                    if group is not None:
                        rendered += "{" + group[0] + "}"
                        cursor = group[1]
                        continue
                argument = _argument_span(source, cursor)
                if argument is None:
                    suggestion_possible = False
                    break
                content_from, content_to, cursor = argument
                argument_text = source[content_from:content_to]
                if not argument_text or argument_text in ",.;:!?)]}":
                    suggestion_possible = False
                    break
                if cursor < len(source) and source[cursor] in "_^":
                    suggestion_possible = False
                rendered += "{" + argument_text + "}"
            if not malformed:
                continue
            suggestions = (Suggestion(f"Use `{rendered}`", rendered),) if suggestion_possible and rendered != command else ()
            findings.append(
                RuleFinding(
                    "tex/macro-arity",
                    "error",
                    f"`{command}` has arity {definition.argument_count}; required arguments " + "must use braced source form.",
                    region_start + match.start(),
                    region_start + max(cursor, match.end()),
                    suggestions=suggestions,
                    data={"macro": command, "arity": definition.argument_count},
                )
            )
    return findings


def _looks_named_object(value: str, user_macros: frozenset[str]) -> bool:
    compact = re.sub(r"\s+", "", value)
    script = r"(?:[_^](?:\{[^{}\n]+\}|\\[A-Za-z@]+|[A-Za-z0-9]))*"
    if re.fullmatch(r"[A-Z]" + script, compact) is not None:
        return True
    if re.fullmatch(rf"\\(?:{_UPPER_GREEK})" + script, compact) is not None:
        return True
    if (
        re.fullmatch(
            r"\\(?:mathcal|mathbb|mathbf|mathrm|mathsf)\{[A-Z][A-Za-z0-9]*\}" + script,
            compact,
        )
        is not None
    ):
        return True
    command = re.match(r"\\[A-Za-z@]+", compact)
    if command is None or command.group(0) not in user_macros:
        return False
    suffix = compact[command.end() :]
    return re.fullmatch(r"(?:\{[^{}\n]+\})*" + script, suffix) is not None


def _manual_cardinality(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    _known, definitions = _macro_inventory(context)
    user_macros = frozenset(definition.name for definition in definitions)
    if r"\cardinality" not in user_macros:
        return []
    findings: list[RuleFinding] = []
    for region_start, region_end in cast(list[tuple[int, int]], _source_analysis(context)["math"]):
        source = context.text[region_start:region_end]
        for match in _MANUAL_CARDINALITY.finditer(source):
            body = (match.group("plain") or match.group("lvert") or "").strip()
            if not _looks_named_object(body, user_macros):
                continue
            replacement = rf"\cardinality{{{body}}}"
            findings.append(
                RuleFinding(
                    "math/manual-cardinality",
                    "warning",
                    f"`{match.group(0)}` looks like the cardinality of the named object " + f"`{body}`. Prefer `{replacement}`.",
                    region_start + match.start(),
                    region_start + match.end(),
                    suggestions=(Suggestion(f"Use `{replacement}`", replacement),),
                )
            )
    return findings


def _argument_span(source: str, start: int) -> tuple[int, int, int] | None:
    """``(content_from, content_to, end)`` for the TeX argument at or after ``start``.

    A braced argument runs to its matching brace and contributes only its
    interior. An unbraced one is the single control word, control symbol, or
    character that TeX itself would read.
    """

    index = _skip_space(source, start)
    if index >= len(source) or source[index] == "}":
        return None
    if source[index] == "{":
        group = _balanced_group(source, index)
        if group is None:
            return None
        return index + 1, group[1] - 1, group[1]
    if source[index] != "\\":
        return index, index + 1, index + 1
    if index + 1 >= len(source):
        return None
    end = index + 2
    while end < len(source) and (source[end].isalpha() or source[end] == "@"):
        end += 1
    return index, end, end


def _argument_start(source: str, end: int) -> tuple[int, int, int] | None:
    """``(content_from, content_to, start)`` for the TeX argument ending at or before ``end``.

    A braced argument is the group whose closing brace precedes ``end``. An
    unbraced one is the single control word, control symbol, or character that
    TeX itself would read.
    """

    index = end - 1
    while index >= 0 and source[index].isspace():
        index -= 1
    if index < 0:
        return None
    if source[index] == "}":
        depth = 0
        scan = index
        while scan >= 0:
            char = source[scan]
            escaped = scan > 0 and source[scan - 1] == "\\"
            if char == "}" and not escaped:
                depth += 1
            elif char == "{" and not escaped:
                depth -= 1
                if depth == 0:
                    return scan + 1, index, scan
            scan -= 1
        return None
    if source[index] == "\\" and index > 0:
        if source[index - 1].isalpha() or source[index - 1] == "@":
            scan = index - 1
            while scan >= 0 and (source[scan].isalpha() or source[scan] == "@"):
                scan -= 1
            return scan + 1, index + 1, scan + 1
        return index, index + 1, index
    scan = index
    while scan > 0 and (source[scan - 1].isalpha() or source[scan - 1] == "@"):
        scan -= 1
    if scan > 0 and source[scan - 1] == "\\":
        scan -= 1
    return scan, index + 1, scan


def _extend_over_groups(source: str, start: int, end: int) -> int:
    """Extend ``end`` over the closing braces that normalization dropped.

    Normalization removes braces, so a match can stop inside the group it came
    from: ``\\overline{\\Agn}`` matches only as far as ``\\Agn``. Reclaiming the
    braces the span leaves unbalanced keeps the reported text, and the range a
    fix replaces, well formed.
    """

    depth = source.count("{", start, end) - source.count("}", start, end)
    while depth > 0 and end < len(source) and source[end] == "}":
        end += 1
        depth -= 1
    return end


def _trailing_argument_prefix(definition: _MacroDefinition) -> re.Pattern[str] | None:
    """Matcher for the fixed text of a body whose last element is its argument.

    Normalization drops braces, so such an argument has no closing delimiter and
    an extent measured in normalized text would run to the end of the math
    region. The argument is delimited on its left instead, so ``_argument_span``
    recovers how far it reaches in the source.
    """

    normalized = _normalize_tex_for_macro_match(definition.replacement).text
    trailing = _TRAILING_ARGUMENT.search(normalized)
    if trailing is None or trailing.group("number") != "1":
        return None
    fixed = normalized[: trailing.start()]
    if "#" in fixed or len(fixed) < 4:
        return None
    return re.compile(re.escape(fixed))


def _leading_argument_prefix(definition: _MacroDefinition) -> re.Pattern[str] | None:
    """Matcher for the fixed text of a body whose first element is its argument.

    The mirror of ``_trailing_argument_prefix``: the argument has no opening
    delimiter in normalized text, but it is delimited on its right, so
    ``_argument_start`` recovers where it began in the source.
    """

    normalized = _normalize_tex_for_macro_match(definition.replacement).text
    leading = _LEADING_ARGUMENT.match(normalized)
    if leading is None or leading.group("number") != "1":
        return None
    fixed = normalized[leading.end() :]
    if "#" in fixed or len(fixed) < 4:
        return None
    return re.compile(re.escape(fixed))


def _fixed_texts(definition: _MacroDefinition) -> tuple[str, ...]:
    normalized = _normalize_tex_for_macro_match(definition.replacement).text
    return tuple(part for part in re.split(r"#[1-9]", normalized) if part)


@functools.lru_cache(maxsize=4)
def _macro_matchers(definitions: tuple[_MacroDefinition, ...]) -> _MacroMatcherIndex:
    """The matchers of one macro collection, built once for all documents that use it."""
    matchers: list[_MacroMatcher] = []
    for definition in definitions:
        fixed = _fixed_texts(definition)
        pattern = _macro_pattern(definition)
        if pattern is not None:
            matchers.append(_MacroMatcher(definition, pattern, None, False, fixed))
            continue
        trailing = _trailing_argument_prefix(definition)
        if trailing is not None:
            matchers.append(_MacroMatcher(definition, None, trailing, False, fixed))
            continue
        leading = _leading_argument_prefix(definition)
        if leading is not None:
            matchers.append(_MacroMatcher(definition, None, leading, True, fixed))
    return _MacroMatcherIndex(matchers)


def _macro_proposals(
    matcher: _MacroMatcher,
    source: str,
    normalized: _NormalizedTex,
    control_word_interiors: frozenset[int],
) -> Iterable[tuple[int, int, str | None]]:
    """Yield ``(from, to, invocation)`` in region coordinates for each authored
    occurrence of ``matcher``'s body, skipping control-word interiors.

    The invocation is None when an argument cannot be recovered from the match.
    """

    definition = matcher.definition
    pattern = matcher.pattern
    if pattern is not None:
        for match in pattern.finditer(normalized.text):
            if match.start() == match.end():
                continue
            source_from = normalized.positions[match.start()]
            source_to = normalized.positions[match.end() - 1] + 1
            source_to = _extend_over_groups(source, source_from, source_to)
            if source_from in control_word_interiors or source_to in control_word_interiors:
                continue
            yield (
                source_from,
                source_to,
                _concrete_invocation(definition, match, source, normalized),
            )
        return

    edge = matcher.edge
    if edge is None:
        return
    for match in edge.finditer(normalized.text):
        edge_from = normalized.positions[match.start()]
        edge_to = normalized.positions[match.end() - 1] + 1
        if edge_from in control_word_interiors or edge_to in control_word_interiors:
            continue
        if matcher.argument_at_start:
            argument = _argument_start(source, edge_from)
            if argument is None:
                continue
            content_from, content_to, source_from = argument
            source_to = _extend_over_groups(source, edge_from, edge_to)
        else:
            argument = _argument_span(source, edge_to)
            if argument is None:
                continue
            content_from, content_to, source_to = argument
            source_from = edge_from
        if source_to in control_word_interiors:
            continue
        yield (
            source_from,
            source_to,
            f"{definition.name}{{{source[content_from:content_to]}}}",
        )


def _source_analysis(context: RuleContext) -> dict[str, object]:
    cached = context.cache.get("authoring/source-analysis")
    if isinstance(cached, dict):
        return cast(dict[str, object], cached)

    lines = core.source_lines(context.text)
    frontmatter = core.source_frontmatter(lines)
    fences = core.source_fences(context.text)
    protected = core.source_protected_map(context.text, frontmatter)
    literal = core.source_literal_protected_map(context.text, frontmatter)
    math = core.pandoc_math_regions(context.text)
    result: dict[str, object] = {
        "lines": lines,
        "frontmatter": frontmatter,
        "fences": fences,
        "protected": protected,
        "literal": literal,
        "math": math,
    }
    context.cache["authoring/source-analysis"] = result
    return result


def _local_macro_names(context: RuleContext) -> set[str]:
    cached = context.cache.get("authoring/local-macros")
    if isinstance(cached, set):
        return cast(set[str], cached)
    literal = cast(bytearray, _source_analysis(context)["literal"])
    visible = core.mask_tex_comments(context.text)
    names: set[str] = set()
    for match in _DECLARATION.finditer(visible):
        if core.protected_overlap(literal, match.start(), match.end()):
            continue
        name = match.group(1) or match.group(2) or match.group(3)
        if name:
            names.add("\\" + name)
    context.cache["authoring/local-macros"] = names
    return names


def _unknown_tex_commands(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    known, _expansions = _macro_inventory(context)
    package_commands, _active_packages = _texstudio_vocabulary(context, _tex(context))
    user_commands = known - package_commands
    aliases = _macro_aliases(context)
    similar_commands: dict[str, list[str]] = {}

    findings: list[RuleFinding] = []
    seen: set[int] = set()
    for start, end in cast(list[tuple[int, int]], _source_analysis(context)["math"]):
        source = context.text[start:end]
        for match in _CONTROL_WORD.finditer(source):
            absolute = start + match.start()
            command = "\\" + match.group(1)
            if absolute in seen or command in known:
                continue
            seen.add(absolute)
            canonical = aliases.get(command)
            if canonical is not None:
                findings.append(_retired_alias_finding(command, canonical, absolute))
                continue
            providers = _texstudio_command_providers(command)
            suggestions: tuple[Suggestion, ...] = ()
            if len(providers) == 1:
                message = f"`{command}` is defined by the `{providers[0]}` package, which this " + f"document does not load. Load it with `\\usepackage{{{providers[0]}}}`."
                data = {
                    "command": command,
                    "kind": "inactive-package",
                    "providers": providers,
                }
            elif providers:
                listed = ", ".join(f"`{name}`" for name in providers[:5])
                extra = len(providers) - 5
                message = f"`{command}` is defined by packages this document does not load: " + listed + (f" (and {extra} more)." if extra > 0 else ".")
                data = {
                    "command": command,
                    "kind": "inactive-package",
                    "providers": providers,
                }
            else:
                if command not in similar_commands:
                    similar_commands[command] = _similar_names(command, known, user_commands)
                similar = similar_commands[command]
                message = f"Undefined control sequence `{command}`: no loaded package, macro " + "file, or definition in this document provides it." + _did_you_mean(similar)
                suggestions = tuple(Suggestion(f"Use `{name}`", name) for name in similar)
                data = {"command": command, "kind": "unknown"}
            findings.append(
                RuleFinding(
                    "tex/unknown-command",
                    "warning",
                    message,
                    absolute,
                    absolute + len(match.group(0)),
                    suggestions=suggestions,
                    data=data,
                )
            )
    return findings


def _choice_of_meaning(names: Sequence[str]) -> str:
    """The hint for notation that more than one macro renders: each macro is one meaning."""

    return f"{len(names)} macros with different meanings; use the macro of the meaning here: " + _joined(list(names), "or") + "."


def _retired_alias_finding(command: str, canonical: tuple[str, ...], start: int) -> RuleFinding:
    """A rename to the one canonical name keeps the meaning, so a batch fix
    may apply it; with several names the author chooses the meaning.
    """
    suggestions = tuple(Suggestion(f"Use `{name}`", name) for name in canonical)
    if len(canonical) == 1:
        message = f"`{command}` is a retired alias of `{canonical[0]}`; use `{canonical[0]}`."
    else:
        message = f"`{command}` is a retired alias of " + _choice_of_meaning([f"`{name}`" for name in canonical])
    return RuleFinding(
        "tex/unknown-command",
        "warning",
        message,
        start,
        start + len(command),
        suggestions=suggestions,
        fix=suggestions[0] if len(canonical) == 1 else None,
        data={"command": command, "kind": "retired-alias", "canonical": canonical},
    )


def _similar_names(name: str, candidates: Iterable[str], preferred: frozenset[str]) -> list[str]:
    """Return up to three likely intended spellings of ``name``.

    Distance is optimal string alignment (Damerau-Levenshtein restricted to
    adjacent transpositions), so a swapped pair of letters is one edit. The
    cutoff is rustc's typo-suggestion bound, ``max(len, 3) // 3`` edits
    (rustc_span::edit_distance::find_best_match_for_name). Only the closest
    candidates are kept. Among them a rearrangement of the same letters (a
    transposed pair) ranks first, then a same-length spelling,
    because a substitution is likelier than a dropped letter,
    then a name in ``preferred`` (for commands: the author's own macros).
    """

    length = len(name.lstrip("\\@"))
    matches = process.extract(
        name,
        list(candidates),
        scorer=OSA.distance,
        score_cutoff=max(length, 3) // 3,
        limit=None,
    )
    if not matches:
        return []
    best = min(int(distance) for _choice, distance, _index in matches)
    closest = [str(choice) for choice, distance, _index in matches if distance == best]
    closest.sort(
        key=lambda choice: (
            sorted(choice) != sorted(name),
            len(choice) != len(name),
            choice not in preferred,
            choice,
        )
    )
    return closest[:3]


def _joined(items: Sequence[str], conjunction: str) -> str:
    """``a``, ``a or b``, ``a, b or c``."""

    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + f" {conjunction} " + items[-1]


def _did_you_mean(names: Sequence[str]) -> str:
    if not names:
        return ""
    return f" Did you mean {_joined([f'`{name}`' for name in names], 'or')}?"


def _command_offsets(source: str, offset: int, command: str) -> list[int]:
    pattern = re.compile(re.escape(command) + r"(?![A-Za-z@])")
    return [offset + match.start() for match in pattern.finditer(source)]


def _notation_consistency(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    findings: list[RuleFinding] = []
    regions = cast(list[tuple[int, int]], _source_analysis(context)["math"])
    for first, second in _NOTATION_VARIANTS:
        first_offsets: list[int] = []
        second_offsets: list[int] = []
        for start, end in regions:
            source = context.text[start:end]
            first_offsets.extend(_command_offsets(source, start, first))
            second_offsets.extend(_command_offsets(source, start, second))
        if not first_offsets or not second_offsets or len(first_offsets) == len(second_offsets):
            continue
        if len(first_offsets) > len(second_offsets):
            majority, majority_count, minority, minority_offsets = (
                first,
                len(first_offsets),
                second,
                second_offsets,
            )
        else:
            majority, majority_count, minority, minority_offsets = (
                second,
                len(second_offsets),
                first,
                first_offsets,
            )
        if majority_count < 2:
            continue
        for start in minority_offsets:
            findings.append(
                RuleFinding(
                    "math/notation-consistency",
                    "info",
                    f"`{minority}` here, but `{majority}` elsewhere ({majority_count} " + "times). Use one form if both mean the same symbol.",
                    start,
                    start + len(minority),
                    suggestions=(Suggestion(f"Use `{majority}`", majority),),
                )
            )
    return findings


def _contained_spans(spans: Iterable[tuple[int, int]]) -> set[tuple[int, int]]:
    """The spans that lie inside another one, found in one pass from the outermost inwards."""
    contained: set[tuple[int, int]] = set()
    reached = -1
    for start, end in sorted(spans, key=lambda span: (span[0], -span[1])):
        if end <= reached:
            contained.add((start, end))
        reached = max(reached, end)
    return contained


def _user_macro_candidates(context: RuleContext, _options: Mapping[str, object]) -> Iterable[RuleFinding]:
    """Per matched source span: macro name -> (definition, concrete invocation).
    The invocation is None when an argument cannot be recovered from the match.

    Name each macro by the call that would replace the matched text, or
    by its signature when an argument could not be recovered.
    """
    _known, definitions = _macro_inventory(context)
    matchers = _macro_matchers(definitions)
    span_candidates: dict[tuple[int, int], dict[str, tuple[_MacroDefinition, str | None]]] = {}
    for start, end in cast(list[tuple[int, int]], _source_analysis(context)["math"]):
        source = context.text[start:end]
        normalized = _normalize_tex_for_macro_match(source)
        if not normalized.text:
            continue
        control_word_interiors = frozenset(offset for command in _CONTROL_WORD.finditer(source) for offset in range(command.start() + 1, command.end()))
        for matcher in matchers.candidates(normalized.text):
            for source_from, source_to, invocation in _macro_proposals(matcher, source, normalized, control_word_interiors):
                span_candidates.setdefault((start + source_from, start + source_to), {})[matcher.definition.name] = (matcher.definition, invocation)

    findings: list[RuleFinding] = []
    contained = _contained_spans(span_candidates)
    for authored_from, authored_to in sorted(span_candidates):
        candidates_by_name = span_candidates[(authored_from, authored_to)]
        if (authored_from, authored_to) in contained and all(definition.argument_count == 0 for definition, _invocation in candidates_by_name.values()):
            continue
        names = sorted(candidates_by_name)
        replacements = [f"`{candidates_by_name[name][1] or _macro_invocation(candidates_by_name[name][0])}`" for name in names]
        matched = " ".join(context.text[authored_from:authored_to].split())
        if len(names) == 1:
            message = f"`{matched}` matches a macro; consider {replacements[0]} instead."
        else:
            message = f"`{matched}` is the notation of " + _choice_of_meaning(replacements)
        suggestions = tuple(Suggestion(f"Use `{invocation}`", invocation) for name in names if (invocation := candidates_by_name[name][1]) is not None)
        findings.append(
            RuleFinding(
                "math/user-macro-candidates",
                "info",
                message,
                authored_from,
                authored_to,
                suggestions=suggestions,
                data={"candidates": tuple(_macro_invocation(candidates_by_name[name][0]) for name in names)},
            )
        )
    return findings


def _script_signature(definition: _MacroDefinition) -> tuple[str, str] | None:
    if definition.argument_count != 1 or definition.optional_first_argument:
        return None
    body = _strip_outer_braces(definition.replacement)
    match = re.match(r"(?:#1|\{\s*#1\s*\})\s*([_^])", body)
    if match is None:
        return None
    argument = _argument_span(body, match.end())
    if argument is None:
        return None
    start, end, after = argument
    marker = _strip_outer_braces(_SCRIPT_STYLE.sub("", body[start:end]))
    if body[after:].strip() or _SCRIPT_SYMBOL.fullmatch(marker) is None:
        return None
    return match[1], marker


def _script_operand(source: str, end: int) -> tuple[int, str] | None:
    """Recover a script base with the existing TeX argument readers.

    TeX's math atom owns its scripts; command arguments remain inside the base.
    See Knuth, The TeXbook, chapter 16 (math lists and sub/superscripts).

    TeX reads adjacent letters as separate atoms.
    """
    argument = _argument_start(source, end)
    if argument is None:
        return None
    content_from, content_to, start = argument
    prefix = source[:start].rstrip()
    if prefix.endswith(("_", "^")):
        base = _script_operand(source, len(prefix) - 1)
        if base is None:
            return None
        return base[0], source[base[0] : end].strip()
    if source[start] == "{":
        cursor = start
        previous = _argument_start(source, cursor)
        while previous is not None and source[previous[2]] == "{":
            cursor = previous[2]
            previous = _argument_start(source, cursor)
        if previous is not None and _CONTROL_WORD.fullmatch(source[previous[0] : previous[1]]):
            return previous[2], source[previous[2] : end].strip()
        return start, source[content_from:content_to]
    operand = source[content_from:content_to]
    if _CONTROL_WORD.fullmatch(operand):
        return start, operand
    if operand and operand[-1].isalnum():
        return content_to - 1, operand[-1]
    return None


def _script_macro_candidates(context: RuleContext) -> Iterable[RuleFinding]:
    _known, definitions = _macro_inventory(context)
    candidates: dict[str, list[str]] = {"^": [], "_": []}
    markers: set[str] = set(_COMMON_SCRIPT_MARKERS)
    for definition in definitions:
        signature = _script_signature(definition)
        if signature is not None:
            position, marker = signature
            candidates[position].append(definition.name)
            markers.add(marker)
    for region_start, region_end in core.pandoc_math_regions(context.text):
        source = context.text[region_start:region_end]
        for script in re.finditer(r"(?<!\\)[_^]", source):
            names = sorted(candidates[script[0]])
            if not names:
                continue
            argument = _argument_span(source, script.end())
            if argument is None:
                continue
            content_from, content_to, end = argument
            marker = _strip_outer_braces(_SCRIPT_STYLE.sub("", source[content_from:content_to]))
            if marker not in markers:
                continue
            operand = _script_operand(source, script.start())
            if operand is None:
                continue
            start, body = operand
            if not body.strip():
                continue
            suggestions = tuple(Suggestion(f"Use `{name}{{{body}}}`", f"{name}{{{body}}}") for name in names)
            yield RuleFinding(
                "math/script-macro-candidates",
                "info",
                "Manual script notation is ambiguous; choose a macro for the intended meaning: " + _joined([f"`{item.replacement}`" for item in suggestions], "or") + ".",
                region_start + start,
                region_start + end,
                suggestions=suggestions,
                data={"candidates": tuple(f"{name}{{…}}" for name in names)},
            )


def _manual_semantic_macros(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    known, _definitions = _macro_inventory(context)
    findings: list[RuleFinding] = []
    for region_start, region_end in cast(list[tuple[int, int]], _source_analysis(context)["math"]):
        source = context.text[region_start:region_end]
        normalized = _normalize_tex_for_macro_match(source)
        for macro, pattern, argument_names in _MANUAL_SEMANTIC_MACROS:
            if macro not in known:
                continue
            for match in pattern.finditer(normalized.text):
                source_from = normalized.positions[match.start()]
                source_to = normalized.positions[match.end() - 1] + 1
                arguments: list[str] = []
                for name in argument_names:
                    capture_from, capture_to = match.span(name)
                    argument_from = normalized.positions[capture_from]
                    argument_to = normalized.positions[capture_to - 1] + 1
                    arguments.append(source[argument_from:argument_to])
                invocation = macro + "".join(f"{{{value}}}" for value in arguments)
                authored_from = region_start + source_from
                authored_to = region_start + source_to
                authored = " ".join(context.text[authored_from:authored_to].split())
                findings.append(
                    RuleFinding(
                        "math/manual-semantic-macro",
                        "warning",
                        f"`{authored}` manually spells the semantic object `{macro}`.",
                        authored_from,
                        authored_to,
                        suggestions=(Suggestion(f"Use `{invocation}`", invocation),),
                        data={"macro": macro},
                    )
                )
    return findings


def _table_caption_id_on_caption(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    lines = core.source_lines(context.text)
    findings: list[RuleFinding] = []
    for located in located_source_nodes(context.text, pandoc_executable()):
        node = located.node
        if node.get("t") != "Table":
            continue
        content = node.get("c")
        if not isinstance(content, list) or not content or not isinstance(content[0], list):
            continue
        identifier = content[0][0]
        if not isinstance(identifier, str) or not identifier.startswith(("tbl:", "tbl-")):
            continue
        first = located.source_range.start.line - 1
        last = located.source_range.end.line
        for line in lines[first:last]:
            match = _TABLE_CAPTION_ID.fullmatch(line.text)
            if match is None or match.group("id") != identifier:
                continue
            caption = "a caption paragraph" if identifier.startswith("tbl-") else "a `: Caption` line"
            findings.append(
                RuleFinding(
                    "table/caption-id-on-caption",
                    "info",
                    f"Put `#{identifier}` on a fenced div around the table and {caption}; keep the caption inside the div.",
                    line.start,
                    line.end,
                    data={"identifier": identifier},
                )
            )
    return findings


def _concrete_invocation(
    definition: _MacroDefinition,
    match: re.Match[str],
    source: str,
    normalized: _NormalizedTex,
) -> str | None:
    """The macro call that reproduces ``match``, with each argument taken from the source."""

    arguments: list[str] = []
    for number in range(1, definition.argument_count + 1):
        group = f"a{number}"
        if group not in match.re.groupindex or match.start(group) == match.end(group):
            return None
        first = normalized.positions[match.start(group)]
        last = normalized.positions[match.end(group) - 1]
        arguments.append("{" + source[first : last + 1] + "}")
    return definition.name + "".join(arguments)


def _authorial_residue(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    protected = cast(bytearray, _source_analysis(context)["protected"])
    findings: list[RuleFinding] = []
    for pattern, kind, description in _AUTHORIAL_RESIDUE:
        for match in pattern.finditer(context.text):
            if core.protected_overlap(protected, match.start(), match.end()):
                continue
            findings.append(
                RuleFinding(
                    "document/authorial-residue",
                    "info",
                    f"{description}: `{match.group(0)}`.",
                    match.start(),
                    match.end(),
                    data={"kind": kind, "marker": match.group(0)},
                )
            )
    return findings


def _raw_tex_regions(context: RuleContext) -> list[tuple[int, int]]:
    cached = context.cache.get("authoring/raw-tex-regions")
    if isinstance(cached, list):
        return cast(list[tuple[int, int]], cached)
    regions: list[tuple[int, int]] = []
    for placed in core.placed_nodes(context):
        if placed.node.get("t") not in {"RawInline", "RawBlock"}:
            continue
        raw = cast(list[PandocJson], placed.node["c"])[1]
        assert isinstance(raw, str), "Pandoc writes raw TeX as text"
        found = context.text.find(raw, placed.start, placed.end) if raw else -1
        if found >= 0:
            regions.append((found, found + len(raw)))
    context.cache["authoring/raw-tex-regions"] = regions
    return regions


def _static_path(value: str) -> bool:
    return bool(value.strip()) and not re.search(r"[\\$#*?]", value) and not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value)


def _candidate_names(path: str, kind: str) -> list[str]:
    if Path(path).suffix:
        return [path]
    if kind == "input":
        return [path, path + ".tex"]
    return [path, *(path + suffix for suffix in _GRAPHICS_EXTENSIONS)]


def _recursive_files(context: RuleContext, root: Path) -> list[Path]:
    record_tree(root)
    key = f"authoring/files/{root.resolve()}"
    cached = context.cache.get(key)
    if isinstance(cached, list):
        return cast(list[Path], cached)
    files = [path for path in root.rglob("*") if record_path(path).is_file()] if root.is_dir() else []
    context.cache[key] = files
    return files


class SearchRoot(NamedTuple):
    """A directory TeX searches, and whether it searches the tree below it (`dir//`)."""

    path: Path
    recursive: bool


def _resolve_in_root(context: RuleContext, root: SearchRoot, names: Sequence[str]) -> Path | None:
    for name in names:
        candidate = record_path(root.path / name).resolve()
        if record_path(candidate).is_file():
            return candidate
    if not root.recursive:
        return None
    files = _recursive_files(context, root.path)
    for name in names:
        normalized = name.replace("\\", "/").removeprefix("./")
        basename = Path(normalized).name
        for candidate in files:
            unix = candidate.as_posix()
            if unix.endswith("/" + normalized) or ("/" not in normalized and candidate.name == basename):
                return candidate
    return None


def _resource_exists(
    context: RuleContext,
    authored: str,
    kind: str,
    graphic_roots: Sequence[str],
) -> bool | None:
    if not _static_path(authored):
        return None
    data = _tex(context)
    source_dir = context.source_path.parent if context.source_path is not None else None
    project_roots = [Path(root).expanduser() for root in _strings(data.get("project_roots"))]
    home = Path(str(data.get("home_directory") or Path.home())).expanduser()
    names = _candidate_names(authored.strip(), kind)

    authored_path = Path(authored.strip()).expanduser()
    if authored_path.is_absolute():
        return any(record_path(authored_path.parent / Path(name).name).is_file() for name in names)

    ordinary: list[SearchRoot] = []
    if source_dir is not None:
        ordinary.append(SearchRoot(source_dir, False))
    ordinary.extend(SearchRoot(root, False) for root in project_roots)
    ordinary.extend(
        (
            SearchRoot(home / ".pandoc" / "styles", True),
            SearchRoot(home / ".pandoc" / "styles" / "macros", True),
            SearchRoot(home / ".pandoc" / "macros", True),
            SearchRoot(home / ".pandoc" / "config", True),
            SearchRoot(home / ".pandoc", False),
            SearchRoot(home / ".pandoc" / "figures", False),
        )
    )
    texinputs = str(data.get("texinputs") or os.environ.get("TEXINPUTS", ""))
    for raw in texinputs.split(os.pathsep):
        if not raw:
            continue
        recursive = raw.endswith("//")
        root = raw[:-2] if recursive else raw
        if root:
            ordinary.append(SearchRoot(Path(root).expanduser(), recursive))

    roots = list(ordinary)
    if kind == "graphics":
        bases = [root for root in [source_dir, *project_roots] if root is not None]
        graphics: list[SearchRoot] = []
        for graphic in graphic_roots:
            if not _static_path(graphic):
                continue
            for base in bases:
                graphics.append(SearchRoot((base / graphic).resolve(), False))
        roots = graphics + roots
    return any(_resolve_in_root(context, root, names) is not None for root in roots)


def _tex_missing_resource(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    if context.source_path is None:
        return []
    regions = _raw_tex_regions(context)
    if not regions:
        return []
    findings: list[RuleFinding] = []
    graphic_roots: list[str] = []
    for start, end in regions:
        source = context.text[start:end]
        for match in _TEX_GRAPHICSPATH.finditer(source):
            graphic_roots.extend(item.group("path").strip() for item in _TEX_GRAPHICSPATH_ENTRY.finditer(match.group("paths")) if item.group("path").strip())
    for start, end in regions:
        source = context.text[start:end]
        for pattern, kind in ((_TEX_INPUT, "input"), (_TEX_GRAPHICS, "graphics")):
            for match in pattern.finditer(source):
                authored = match.group("path")
                exists = _resource_exists(context, authored, kind, graphic_roots)
                if exists is not False:
                    continue
                path_start = start + match.start("path")
                findings.append(
                    RuleFinding(
                        "tex/missing-resource",
                        "warning",
                        f"Can't find `{authored}` for `{match.group('cmd')}` relative to " + "this document or on the TeX search path.",
                        path_start,
                        path_start + len(authored),
                        data={"kind": kind, "path": authored},
                    )
                )
    return findings


def _reference_data(context: RuleContext) -> Mapping[str, object]:
    return _references(context)


def _reference_parts(key: str) -> tuple[str, str, str] | None:
    colon = key.find(":")
    hyphen = key.find("-")
    index = colon if colon > 0 and (hyphen < 0 or colon < hyphen) else hyphen
    if index <= 0 or index >= len(key) - 1:
        return None
    return key[:index], key[index], key[index + 1 :]


class _SemanticTerm(NamedTuple):
    """A key such as `term:def:cells/morphism`: a term that a block declares."""

    owner: str
    selector: str


def _semantic_term(key: str, data: Mapping[str, object]) -> _SemanticTerm | None:
    prefix = data.get("term_prefix")
    if not isinstance(prefix, str) or not prefix or not key.startswith(prefix):
        return None
    owner, _slash, selector = key.removeprefix(prefix).partition("/")
    return _SemanticTerm(owner, selector) if owner else None


def _reference_family(key: str, data: Mapping[str, object]) -> str | None:
    """The family of a cross-reference, or None for the key of a bibliography.

    A term has the family of the block that declares it. With an unknown one it
    is still no work of a bibliography.
    """
    term = _semantic_term(key, data)
    if term is not None:
        return _reference_family(term.owner, data) or str(data["term_prefix"])
    parts = _reference_parts(key)
    if parts is None:
        return None
    prefix = parts[0]
    aliases = _mapping(data.get("family_aliases"))
    if prefix in aliases:
        return str(aliases[prefix])
    families = set(_strings(data.get("reference_families")))
    return prefix if prefix in families else None


def _range(value: object) -> tuple[int, int]:
    mapping = _mapping(value)
    start = mapping.get("from")
    end = mapping.get("to")
    return (
        int(start) if isinstance(start, (int, float)) else 0,
        int(end) if isinstance(end, (int, float)) else 0,
    )


def _div_rule_findings(context: RuleContext, rule: str) -> list[RuleFinding]:
    data = _reference_data(context)
    referenceable = set(_strings(data.get("referenceable_div_classes")))
    proof = set(_strings(data.get("proof_div_classes")))
    theorem_families = set(_strings(data.get("theorem_families")))
    findings: list[RuleFinding] = []
    for placed in core.placed_nodes(context):
        node = placed.node
        if node.get("t") != "Div":
            continue
        content = node.get("c")
        if not isinstance(content, list) or len(content) != 2:
            continue
        attr = core.pandoc_attr(content[0])
        if attr is None:
            continue
        identifier, authored_classes, _properties = attr
        classes = [item.casefold() for item in authored_classes]
        refs = [item for item in classes if item in referenceable]
        proofs = [item for item in classes if item in proof]
        needles = tuple(item for item in (f"#{identifier}" if identifier else "", *(f".{class_name}" for class_name in authored_classes)) if item)
        start, end = placed.locate(context.text, needles or (":::",))
        if rule == "reference/multiple-theorem-classes" and len(refs) > 1:
            findings.append(
                RuleFinding(
                    rule,
                    "error",
                    "Div has more than one theorem class (" + ", ".join(f"`.{name}`" for name in refs) + "), so its numbering is ambiguous. Keep one.",
                    start,
                    end,
                )
            )
        elif rule == "reference/theorem-proof-class-conflict" and refs and proofs:
            findings.append(
                RuleFinding(
                    rule,
                    "error",
                    f"Div is both a numbered `.{refs[0]}` and an unnumbered " + f"`.{proofs[0]}`. Remove one class.",
                    start,
                    end,
                )
            )
        elif rule == "reference/proof-id-no-target" and identifier and proofs:
            findings.append(
                RuleFinding(
                    rule,
                    "info",
                    f"`#{identifier}` cannot be referenced: `.{proofs[0]}` blocks are " + "unnumbered.",
                    start,
                    end,
                )
            )
        elif rule == "reference/missing-theorem-class" and identifier and not proofs and not refs:
            family = _reference_family(identifier, data)
            if family in theorem_families:
                family_classes = sorted(str(class_name) for class_name, prefix in _mapping(data.get("theorem_class_to_prefix")).items() if prefix == family)
                example = f", e.g. `.{family_classes[0]}`," if family_classes else ""
                findings.append(
                    RuleFinding(
                        rule,
                        "error",
                        f"`#{identifier}` is a `{family}:` ID, but the div has no theorem " + f"class. Add one{example} or change the ID.",
                        start,
                        end,
                        data={
                            "identifier": identifier,
                            "family": family,
                            "classes": tuple(authored_classes),
                        },
                    )
                )
    return findings


def _reference_remainder(key: str, family: str) -> str:
    """The part of a reference key after its family prefix, without case: all of a key that has no family."""
    parts = _reference_parts(key) if family else None
    return (parts[2] if parts else key).casefold()


def _reference_tokens(remainder: str) -> frozenset[str]:
    return frozenset(re.split(r"[:_-]+", remainder))


class _ReferenceIndex:
    """The defined references, by the words and the family of their keys."""

    def __init__(self, resolutions: Mapping[str, object], data: Mapping[str, object], tex_source: bool) -> None:
        self._keys: list[str] = []
        self._by_word: dict[tuple[str, str], list[int]] = {}
        self._by_remainder: dict[str, list[tuple[int, str]]] = {}
        self._found: dict[tuple[str, str], tuple[list[str], list[str]]] = {}
        for raw_key, resolution in resolutions.items():
            if _mapping(resolution).get("status") == "missing":
                continue
            key = str(raw_key)
            family = _reference_family(key, data)
            if family is None:
                # In Markdown such a key is an ordinary anchor; LaTeX refers to any label.
                if not tex_source:
                    continue
                family = ""
            position = len(self._keys)
            self._keys.append(key)
            remainder = _reference_remainder(key, family)
            self._by_remainder.setdefault(remainder, []).append((position, family))
            for word in _reference_tokens(remainder):
                self._by_word.setdefault((family, word), []).append(position)

    def candidates(self, key: str, family: str) -> tuple[list[str], list[str]]:
        """The keys of `family` that share a word with `key`, and the keys of other families with the same rest."""
        asked = (key, family)
        if asked not in self._found:
            remainder = _reference_remainder(key, family)
            shared = {position for word in _reference_tokens(remainder) for position in self._by_word.get((family, word), ())}
            self._found[asked] = (
                [self._keys[position] for position in sorted(shared)],
                [self._keys[position] for position, other in self._by_remainder.get(remainder, ()) if other != family],
            )
        return self._found[asked]


def _snapshot_rule_findings(context: RuleContext, rule: str) -> list[RuleFinding]:
    """A same-stem key under another prefix is the likeliest intent; then
    the same-prefix keys closest to this one.
    """
    data = _reference_data(context)
    snapshot = _mapping(data.get("snapshot"))
    resolutions = _mapping(data.get("resolutions"))
    findings: list[RuleFinding] = []

    definitions = snapshot.get("definitions")
    if isinstance(definitions, Sequence) and not isinstance(definitions, str):
        for raw in definitions:
            definition = _mapping(raw)
            key = str(definition.get("key") or "")
            start, end = _range(definition.get("range"))
            resolution = _mapping(resolutions.get(key))
            if rule == "reference/duplicate-workspace-definition" and resolution.get("status") == "duplicate":
                resolution_definitions = resolution.get("definitions")
                sites = (
                    [str(_mapping(item).get("documentPath") or "") for item in resolution_definitions]
                    if isinstance(resolution_definitions, Sequence) and not isinstance(resolution_definitions, str)
                    else []
                )
                findings.append(
                    RuleFinding(
                        rule,
                        "error",
                        f"`#{key}` is defined more than once: {', '.join(sites)}.",
                        start,
                        end,
                        data={"key": key, "definition_paths": tuple(sites)},
                    )
                )

    occurrences = snapshot.get("occurrences")
    if rule == "reference/missing-workspace-definition" and isinstance(occurrences, Sequence) and not isinstance(occurrences, str):
        index = _ReferenceIndex(resolutions, data, context.tex_source)
        for raw in occurrences:
            occurrence = _mapping(raw)
            key = str(occurrence.get("key") or "")
            resolution = _mapping(resolutions.get(key))
            if resolution.get("status") != "missing":
                continue
            candidates, cross_family = index.candidates(key, str(occurrence.get("family") or ""))
            likely = sorted(cross_family) or [str(choice) for choice, _distance, _index in process.extract(key, candidates, scorer=OSA.distance, limit=3)]
            start, end = _range(occurrence.get("range"))
            # The text around the key in the source, as in `@{key}` and `@{term:key/selector}`.
            # A key in a TeX command, such as `\cref{key}`, has an empty one.
            wrapper = _mapping(occurrence.get("wrapper"))
            before, after = str(wrapper.get("before", "@")), str(wrapper.get("after", ""))
            sigil = "@" if before else ""
            findings.append(
                RuleFinding(
                    rule,
                    "error",
                    f"Undefined reference `{sigil}{key}`." + _did_you_mean([f"{sigil}{item}" for item in likely]),
                    start,
                    end,
                    suggestions=tuple(Suggestion(f"Use `{before}{item}{after}`", f"{before}{item}{after}") for item in likely),
                    data={
                        "key": key,
                        "same_family_candidates": tuple(sorted(candidates)),
                        "cross_family_candidates": tuple(sorted(cross_family)),
                    },
                )
            )
        findings.extend(_undeclared_terms(context, rule))
    return findings


def _undeclared_terms(context: RuleContext, rule: str) -> Iterable[RuleFinding]:
    """The citations of a term that its block does not declare: the export stops at them.

    The snapshot gives the terms of the blocks of this document, and
    `references.terms` those of the other documents: `{key: [selector, ...]}`.
    """
    data = _reference_data(context)
    resolutions = _mapping(data.get("resolutions"))
    declared = {str(key): set(_strings(selectors)) for key, selectors in _mapping(data.get("terms")).items()}
    definitions = _mapping(data.get("snapshot")).get("definitions")
    for raw in cast(Sequence[object], definitions) if isinstance(definitions, list) else ():
        definition = _mapping(raw)
        terms = definition.get("terms")
        if isinstance(terms, list):
            selectors = declared.setdefault(str(definition.get("key")), set())
            selectors.update(str(_mapping(form).get("selector")) for form in cast(list[object], terms))
    for placed in _citing_nodes(context):
        for key in _cite_items(cast(Mapping[str, object], placed.node)):
            term = _semantic_term(key, data)
            # Without a resolution the host did not look for the block, and a missing one has its own finding.
            if term is None or _mapping(resolutions.get(term.owner)).get("status") in (None, "missing"):
                continue
            selectors = declared.get(term.owner, set())
            if term.selector in selectors:
                continue
            span = _key_span(context, placed, key)
            start, end = span or (placed.start, placed.end)
            named = sorted(selectors - {""})
            similar = [str(name) for name, _distance, _index in process.extract(term.selector, named, scorer=OSA.distance, limit=3)]
            base = f"{data['term_prefix']}{term.owner}"
            known = f" It declares {', '.join(f'`{name}`' for name in named)}." if named else " It declares no terms."
            yield RuleFinding(
                rule,
                "error",
                f"The block `#{term.owner}` declares no term for `@{key}`." + known,
                start,
                end,
                suggestions=tuple(Suggestion(f"Use `{base}/{name}`", "@{" + f"{base}/{name}" + "}") for name in similar) if span else (),
                data={"key": key},
            )


def _cite_items(node: Mapping[str, object]) -> list[str]:
    content = node.get("c")
    if not isinstance(content, list):
        return []
    typed_content = cast(list[object], content)
    if len(typed_content) != 2:
        return []
    citations = typed_content[0]
    if not isinstance(citations, list):
        return []
    typed_citations = cast(list[object], citations)
    result: list[str] = []
    for citation in typed_citations:
        item = _mapping(citation)
        citation_id = item.get("citationId")
        if isinstance(citation_id, str):
            result.append(citation_id)
    return result


def _cite_is_plain(node: Mapping[str, object]) -> bool:
    """Whether every citation in the group is a bare `@key`: no prefix, suffix or
    locator, and not author-suppressed or in-text. Only such a group can be
    rewritten from its keys alone without losing authored text."""

    content = cast(list[object], node.get("c"))
    for citation in cast(list[object], content[0]):
        item = _mapping(citation)
        if item.get("citationPrefix") or item.get("citationSuffix"):
            return False
        if _mapping(item.get("citationMode")).get("t") != "NormalCitation":
            return False
    return True


def _cite_source(node: Mapping[str, object]) -> str:
    content = node.get("c")
    if not isinstance(content, list):
        return ""
    typed_content = cast(list[object], content)
    if len(typed_content) != 2:
        return ""
    return pandoc_plain(cast(PandocJson, typed_content[1]))


def _citing_nodes(context: RuleContext) -> list[core.PlacedNode]:
    return [placed for placed in core.placed_nodes(context) if placed.node.get("t") == "Cite"]


def _key_span(context: RuleContext, placed: core.PlacedNode, key: str) -> tuple[int, int] | None:
    """The source span of a key with its `@` in a citation, or None when the source spells it another way."""
    start, _end = placed.locate(context.text, (_cite_source(cast(Mapping[str, object], placed.node)),))
    # A key goes on over one mark of punctuation when a letter or digit follows.
    spelling = re.compile(r"@(?:\{" + re.escape(key) + r"\}|" + re.escape(key) + r"(?![\w]|[:.#$%&+?<>~/-]\w))")
    found = spelling.search(context.text, start, placed.end)
    return None if found is None else found.span()


class _MisnamedBlock(NamedTuple):
    """A theorem block whose ID has another prefix than its class takes."""

    key: str
    authored_class: str
    corrected: str
    start: int
    end: int


def _misnamed_blocks(context: RuleContext) -> list[_MisnamedBlock]:
    """The theorem blocks with an ID whose prefix is not that of their class.

    A `prefix:` that is no family counts: a reference finds its block by the
    family, so nothing can refer to `#q:main` on a `.question`. An ID without a
    prefix, like `#main-result`, is an ordinary anchor and no attempt at one.
    """
    data = _reference_data(context)
    class_to_prefix = {str(key).casefold(): str(value) for key, value in _mapping(data.get("theorem_class_to_prefix")).items()}
    referenceable = set(_strings(data.get("referenceable_div_classes")))
    proof = set(_strings(data.get("proof_div_classes")))
    blocks: list[_MisnamedBlock] = []
    for placed in core.placed_nodes(context):
        if placed.node.get("t") != "Div":
            continue
        content = placed.node.get("c")
        attr = core.pandoc_attr(content[0]) if isinstance(content, list) and len(content) == 2 else None
        if attr is None or not attr[0]:
            continue
        key = attr[0]
        classes = [item.casefold() for item in attr[1]]
        authored = next((item for item in classes if item in referenceable), None)
        parts = _reference_parts(key)
        if authored is None or parts is None or proof.intersection(classes):
            continue
        _prefix, separator, remainder = parts
        family = _reference_family(key, data)
        expected = class_to_prefix.get(authored)
        if expected is None or family == expected or (family is None and separator != ":"):
            continue
        start, end = placed.locate(context.text, (f"#{key}", f'"{key}"'))
        blocks.append(_MisnamedBlock(key, authored, f"{expected}{separator}{remainder}", start, end))
    return blocks


def _class_family_mismatch(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    """The blocks whose ID has the wrong prefix, and the references that this breaks.

    The host gives the blocks of the other documents in
    `references.misnamed_labels`: `{key: {"documentPath": str, "corrected": str}}`.
    """
    data = _reference_data(context)
    blocks = _misnamed_blocks(context)
    findings: list[RuleFinding] = []
    for block in blocks:
        parts = _reference_parts(block.corrected)
        assert parts is not None, "A corrected ID has a prefix"
        findings.append(
            RuleFinding(
                "reference/class-family-mismatch",
                "error",
                f"A `.{block.authored_class}` div takes a `{parts[0]}{parts[1]}` ID, but "
                + f"this one is `#{block.key}`. Change the ID to `#{block.corrected}` or "
                + "change the class.",
                block.start,
                block.end,
                suggestions=(Suggestion(f"Use `#{block.corrected}`", f"#{block.corrected}"),) if context.text.startswith("#", block.start) else (),
            )
        )
    places = {key: (str(_mapping(label).get("corrected")), f"in {_mapping(label).get('documentPath')}") for key, label in _misnamed_elsewhere(data).items()}
    places |= {block.key: (block.corrected, f"at line {context.text.count(chr(10), 0, block.start) + 1}") for block in blocks}
    for placed in _citing_nodes(context) if places else ():
        for cited in _cite_items(cast(Mapping[str, object], placed.node)):
            term = _semantic_term(cited, data)
            key = cited if term is None else term.owner
            if key not in places or _reference_family(key, data) is not None:
                continue
            corrected, place = places[key]
            span = _key_span(context, placed, cited)
            start, end = span or (placed.start, placed.end)
            replacement = "@" + corrected if term is None else "@{" + cited.replace(key, corrected, 1) + "}"
            findings.append(
                RuleFinding(
                    "reference/class-family-mismatch",
                    "error",
                    f"`@{cited}` cannot find the block `#{key}` {place}: its ID needs the prefix of its class. Use `{corrected}` there and here.",
                    start,
                    end,
                    suggestions=(Suggestion(f"Use `{replacement}`", replacement),) if span else (),
                    data={"key": key},
                )
            )
    return findings


def _misnamed_elsewhere(data: Mapping[str, object]) -> Mapping[str, object]:
    return _mapping(data.get("misnamed_labels"))


def _bibliography_paths(context: RuleContext) -> list[Path]:
    """The files of the document's bibliography.

    The files are ``references.bibliographies`` from the lint context when the
    host supplies them (the host's citation renderer uses the same list), else
    the document's own ``bibliography`` metadata. Relative paths resolve from
    the document's directory.
    """

    base = context.source_path.parent if context.source_path is not None else Path.cwd()
    configured = _reference_data(context).get("bibliographies")
    if configured is not None:
        return [base / Path(item).expanduser() for item in _strings(configured)]
    return _authored_bibliographies(context, base)


def _authored_bibliographies(context: RuleContext, base: Path) -> list[Path]:
    value = _mapping(context.pandoc_document.get("meta")).get("bibliography")
    authored = core.meta_strings(cast(PandocJson, value)) if value is not None else []
    return [base / Path(item).expanduser() for item in authored]


def _citation_keys(context: RuleContext) -> frozenset[str] | None:
    """Keys of the document's bibliography, or None when it has none to check against.

    With one of the files missing or malformed no key can be judged: the
    entry can be in that file. Another file than the document is wrong then,
    so the check of the document goes on without this one rule.
    """
    paths = _bibliography_paths(context)
    keys = set[str]()
    for path in paths:
        try:
            keys |= bibliography_keys(path)
        except OSError, ValueError:
            return None
    return frozenset(keys) if paths else None


def _unreadable_bibliographies(context: RuleContext, start: int, end: int) -> Iterable[RuleFinding]:
    """Each file of the bibliography that gives no keys, at the citation that needs it.

    ``pandoc/missing-resource`` reports a missing file at the metadata that names it.
    """
    base = context.source_path.parent if context.source_path is not None else Path.cwd()
    named = {path.resolve() for path in _authored_bibliographies(context, base)}
    for path in _bibliography_paths(context):
        missing = not record_path(path).is_file()
        if missing and path.resolve() in named and context.source_path is not None:
            continue
        try:
            _ = bibliography_keys(path)
        except (OSError, ValueError) as error:
            cause = "The file does not exist." if missing else str(error)
            yield RuleFinding(
                "citation/unreadable-bibliography",
                "error",
                f"The citations are not checked against the bibliography `{path.name}`. {cause}",
                start,
                end,
                data={"path": str(path)},
            )


def _citation_findings(context: RuleContext, rule: str) -> list[RuleFinding]:
    """Rendered, `[@fig:a; @smith2020]` is "fig. 1, (Smith 2020)" and two
    adjacent brackets are "fig. 1 (Smith 2020)": both read as the figure
    being credited to the source. A connecting word keeps them apart:
    "fig. 1 and (Smith 2020)".
    """
    data = _reference_data(context)
    citing = _citing_nodes(context)
    # A document reads its bibliography for the citations that it has: without
    # one, no entry of the bibliography can change its findings.
    cites_a_work = any(_reference_family(key, data) is None for placed in citing for key in _cite_items(cast(Mapping[str, object], placed.node)))
    citation_keys = _citation_keys(context) if rule == "citation/missing-bibliography-entry" and cites_a_work else None
    # `reference/class-family-mismatch` reports a key that names a block.
    misnamed = set[str]() if citation_keys is None else {block.key for block in _misnamed_blocks(context)} | set(_misnamed_elsewhere(data))
    findings: list[RuleFinding] = []
    if rule == "citation/unreadable-bibliography":
        if not cites_a_work:
            return findings
        first = next(placed for placed in citing if any(_reference_family(key, data) is None for key in _cite_items(cast(Mapping[str, object], placed.node))))
        return list(_unreadable_bibliographies(context, *first.locate(context.text, (_cite_source(cast(Mapping[str, object], first.node)),))))
    similar_keys: dict[str, list[str]] = {}
    for placed in citing:
        node = placed.node
        node_mapping = cast(Mapping[str, object], node)
        keys = _cite_items(node_mapping)
        cluster = _cite_source(node_mapping)
        start, end = placed.locate(context.text, (cluster,))
        families = [_reference_family(key, data) for key in keys]
        supported = sum(family is not None for family in families)
        if rule == "citation/mixed-reference-types" and supported > 0 and supported < len(keys):
            references = [key for key, family in zip(keys, families, strict=True) if family]
            citations = [key for key, family in zip(keys, families, strict=True) if not family]
            reference_text = f"@{references[0]}" if len(references) == 1 else "[" + "; ".join(f"@{key}" for key in references) + "]"
            citation_text = "[" + "; ".join(f"@{key}" for key in citations) + "]"
            parts = [reference_text, citation_text]
            if families[0] is None:
                parts.reverse()
            rewrite = " and ".join(parts)
            fix = Suggestion(f"Use `{rewrite}`", rewrite) if _cite_is_plain(node_mapping) else None
            findings.append(
                RuleFinding(
                    rule,
                    "warning",
                    f"`{' '.join(cluster.split())}` combines a cross-reference and a "
                    + "bibliography citation, so the output reads as if the referenced "
                    + f"item comes from the cited work. Write `{rewrite}` instead.",
                    start,
                    end,
                    suggestions=() if fix is None else (fix,),
                    fix=fix,
                )
            )
        if rule == "citation/missing-bibliography-entry" and citation_keys is not None:
            for key, family in zip(keys, families, strict=True):
                if family is not None or key in misnamed or key in citation_keys or cited_key(key) in citation_keys:
                    continue
                span = _key_span(context, placed, key)
                if key not in similar_keys:
                    similar_keys[key] = _similar_names(key, citation_keys, frozenset())
                similar = similar_keys[key]
                braced = span is not None and context.text.startswith("@{", span[0])
                suggestions = (
                    tuple(
                        Suggestion(
                            f"Use `@{name}`",
                            "@{" + name + "}" if braced else "@" + name,
                        )
                        for name in similar
                    )
                    if span is not None
                    else ()
                )
                findings.append(
                    RuleFinding(
                        rule,
                        "error",
                        f"`@{key}` is not in the bibliography." + _did_you_mean([f"@{name}" for name in similar]),
                        *(span or (start, start)),
                        suggestions=suggestions,
                        data={"key": key},
                    )
                )
    return findings


def _wikilink_findings(context: RuleContext, rule: str) -> list[RuleFinding]:
    """Report wikilinks by the host's resolution of their targets.

    The host owns the workspace, so `wikilinks.resolutions` maps each target, the
    text before `#` and `|`, to `{"status": "resolved", "relative": bool,
    "canonical": str}`, `{"status": "ambiguous", "candidates": [{"path",
    "canonical"}]}` or `{"status": "missing"}`. Without that context there is no
    workspace to resolve against, and the rules report nothing.
    """
    resolutions = _mapping(_wikilinks(context).get("resolutions"))
    findings: list[RuleFinding] = []
    for placed in core.placed_nodes(context):
        node = placed.node
        if node.get("t") != "Link":
            continue
        content = node.get("c")
        if not isinstance(content, list) or len(content) != 3:
            continue
        attributes, _label, target = content
        if not (
            isinstance(attributes, list)
            and len(attributes) == 3
            and isinstance(attributes[1], list)
            and "wikilink" in attributes[1]
            and isinstance(target, list)
            and isinstance(target[0], str)
        ):
            continue
        name = target[0].split("#", 1)[0].strip()
        if not name:
            continue
        opener = context.text.find("[[" + name, placed.start, placed.end)
        if opener < 0:
            continue
        start = opener + 2
        end = start + len(name)
        resolution = _mapping(resolutions.get(name))
        status = resolution.get("status")
        if rule == "link/missing-wikilink-target" and status == "missing":
            findings.append(
                RuleFinding(
                    rule,
                    "warning",
                    f"No workspace document is named `{name}`.",
                    start,
                    end,
                )
            )
        if rule == "link/ambiguous-wikilink" and status == "ambiguous":
            candidates = [_mapping(candidate) for candidate in cast(Sequence[object], resolution["candidates"])]
            findings.append(
                RuleFinding(
                    rule,
                    "error",
                    f"`{name}` names more than one document: " + ", ".join(f"`{candidate.get('path')}`" for candidate in candidates) + ".",
                    start,
                    end,
                    suggestions=tuple(
                        Suggestion(
                            f"Link to `{candidate['canonical']}`",
                            str(candidate["canonical"]),
                        )
                        for candidate in candidates
                    ),
                )
            )
        if rule == "link/relative-wikilink" and status == "resolved" and resolution.get("relative") is True:
            canonical = str(resolution["canonical"])
            fix = Suggestion(f"Use `{canonical}`", canonical)
            findings.append(
                RuleFinding(
                    rule,
                    "warning",
                    f"`{name}` is a relative path; a move breaks it. Link to `{canonical}`.",
                    start,
                    end,
                    suggestions=(fix,),
                    fix=fix,
                )
            )
    return findings


def _wikilink_check(rule: str) -> RuleCheck:
    def check(
        context: RuleContext,
        options: Mapping[str, object],
        /,
    ) -> Iterable[RuleFinding]:
        del options
        return _wikilink_findings(context, rule)

    return check


def _tikz_compile_errors(
    context: RuleContext,
    _options: Mapping[str, object],
) -> Iterable[RuleFinding]:
    tikz = _mapping(_compiler(context).get("tikz"))
    value = tikz.get("diagnostics")
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    findings: list[RuleFinding] = []
    for raw in value:
        item = _mapping(raw)
        start, end = _range(item)
        message = item.get("message")
        if isinstance(message, str):
            findings.append(
                RuleFinding(
                    "tikz/compile-error",
                    "error",
                    message,
                    start,
                    end,
                )
            )
    return findings


def _div_check(rule: str) -> RuleCheck:
    def check(
        context: RuleContext,
        options: Mapping[str, object],
        /,
    ) -> Iterable[RuleFinding]:
        del options
        return _div_rule_findings(context, rule)

    return check


def _snapshot_check(rule: str) -> RuleCheck:
    def check(
        context: RuleContext,
        options: Mapping[str, object],
        /,
    ) -> Iterable[RuleFinding]:
        del options
        return _snapshot_rule_findings(context, rule)

    return check


def _citation_check(rule: str) -> RuleCheck:
    def check(
        context: RuleContext,
        options: Mapping[str, object],
        /,
    ) -> Iterable[RuleFinding]:
        del options
        return _citation_findings(context, rule)

    return check


def register_authoring_rules(registry: RuleRegistry) -> None:
    """Register the domain-specific authoring lint rules."""

    registry.register_many(
        (
            LintRule(
                "tex/unknown-command",
                "TeX command in math that no loaded package or macro defines.",
                check=_unknown_tex_commands,
            ),
            LintRule(
                "tex/header-includes-text",
                "A header-includes entry that Pandoc reads as text, not TeX.",
                RuleLevel.ERROR,
                _header_includes_text,
            ),
            LintRule(
                "math/notation-consistency",
                "Document uses both forms of a symbol, e.g. \\epsilon and \\varepsilon.",
                RuleLevel.INFO,
                _notation_consistency,
            ),
            LintRule(
                "math/user-macro-candidates",
                "Math that one of the user's macros can express.",
                RuleLevel.HINT,
                _user_macro_candidates,
            ),
            LintRule(
                "math/script-macro-candidates",
                "Symbolic scripts with several possible semantic macro meanings.",
                RuleLevel.HINT,
                lambda context, options: _script_macro_candidates(context),
            ),
            LintRule(
                "math/manual-semantic-macro",
                "Manual notation bypasses a configured semantic macro.",
                check=_manual_semantic_macros,
            ),
            LintRule(
                "math/house-delimiter-macro",
                "Manual sized delimiters duplicate a configured house delimiter macro.",
                check=_house_delimiter_macros,
            ),
            LintRule(
                "tex/macro-arity",
                "Configured semantic macro arguments must use the declared braced arity.",
                RuleLevel.ERROR,
                _semantic_macro_arity,
            ),
            LintRule(
                "math/manual-cardinality",
                "Bare bars around a named object should use the configured cardinality macro.",
                check=_manual_cardinality,
            ),
            LintRule(
                "table/caption-id-on-caption",
                "Table reference ID belongs on the fenced div that contains its caption.",
                RuleLevel.INFO,
                _table_caption_id_on_caption,
            ),
            LintRule(
                "document/authorial-residue",
                "Unfinished notes and placeholders: TODO, FIXME, ???, citation needed.",
                RuleLevel.INFO,
                _authorial_residue,
            ),
            LintRule(
                "tex/missing-resource",
                "File named by \\input, \\include or \\includegraphics cannot be found.",
                check=_tex_missing_resource,
            ),
            LintRule(
                "reference/multiple-theorem-classes",
                "Fenced div declares more than one referenceable theorem class.",
                RuleLevel.ERROR,
                _div_check("reference/multiple-theorem-classes"),
            ),
            LintRule(
                "reference/theorem-proof-class-conflict",
                "Fenced div is both a numbered theorem and an unnumbered proof.",
                RuleLevel.ERROR,
                _div_check("reference/theorem-proof-class-conflict"),
            ),
            LintRule(
                "reference/proof-id-no-target",
                "Proof div has an ID, but proofs cannot be referenced.",
                RuleLevel.INFO,
                _div_check("reference/proof-id-no-target"),
            ),
            LintRule(
                "reference/missing-theorem-class",
                "Div has a theorem ID but no theorem class.",
                RuleLevel.ERROR,
                _div_check("reference/missing-theorem-class"),
            ),
            LintRule(
                "reference/duplicate-workspace-definition",
                "Cross-reference ID defined more than once.",
                RuleLevel.ERROR,
                _snapshot_check("reference/duplicate-workspace-definition"),
            ),
            LintRule(
                "reference/class-family-mismatch",
                "Theorem class and ID prefix disagree.",
                RuleLevel.ERROR,
                _class_family_mismatch,
            ),
            LintRule(
                "reference/missing-workspace-definition",
                "Cross-reference to an ID that no document defines.",
                RuleLevel.ERROR,
                check=_snapshot_check("reference/missing-workspace-definition"),
                reads_tex=True,
            ),
            LintRule(
                "citation/mixed-reference-types",
                "One citation group holds both a cross-reference and a bibliography citation.",
                check=_citation_check("citation/mixed-reference-types"),
            ),
            LintRule(
                "citation/missing-bibliography-entry",
                "Citation key is not in the bibliography.",
                RuleLevel.ERROR,
                _citation_check("citation/missing-bibliography-entry"),
            ),
            LintRule(
                "citation/unreadable-bibliography",
                "Bibliography cannot be read, so the citations are not checked against it.",
                RuleLevel.ERROR,
                _citation_check("citation/unreadable-bibliography"),
            ),
            LintRule(
                "link/missing-wikilink-target",
                "Wikilink names no workspace document.",
                check=_wikilink_check("link/missing-wikilink-target"),
            ),
            LintRule(
                "link/ambiguous-wikilink",
                "Wikilink names more than one workspace document.",
                RuleLevel.ERROR,
                _wikilink_check("link/ambiguous-wikilink"),
            ),
            LintRule(
                "link/relative-wikilink",
                "Wikilink is a relative path instead of a workspace name.",
                check=_wikilink_check("link/relative-wikilink"),
            ),
            LintRule(
                "tikz/compile-error",
                "TikZ diagram does not compile.",
                RuleLevel.ERROR,
                _tikz_compile_errors,
            ),
        )
    )


__all__ = ("TexContextVocabulary", "register_authoring_rules", "tex_context_vocabulary")
