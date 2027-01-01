"""A document as the annotated text that a grammar checker reads.

LanguageTool checks a text with markup when the caller says which parts are markup
(the `data` parameter of its `/v2/check`, its `AnnotatedText` in Java). The positions of
its answer are places in the whole source, so nobody has to map them back.

The mathematics and the raw TeX of a Pandoc document are constituents of its sentences.
Each is markup that reads as the letter `X`, with the punctuation that ends it: the
author writes the comma or the full stop of the sentence inside display math. The blank
lines around display math are part of its markup, so the sentence goes on across it.
"""

from __future__ import annotations

import re
from typing import NotRequired, TypedDict

from flowmark.lint_rules import pandoc_source_spans
from flowmark.pandoc_lint import PandocJson

_TRAILING_PUNCTUATION = re.compile(r"([,.;:!?])\s*(?:\\end\{[^}]+\}\s*)?$")
_PLACEHOLDER = "X"


class ProsePart(TypedDict):
    text: str


class MarkupPart(TypedDict):
    markup: str
    interpretAs: NotRequired[str]


class AnnotatedText(TypedDict):
    """The parts in order; together they are the whole source."""

    annotation: list[ProsePart | MarkupPart]


def _tex_constituent(node: dict[str, PandocJson]) -> tuple[bool, str] | None:
    """Whether the TeX of a node is a display of its own, and its source; None for another node."""
    content = node.get("c")
    if not isinstance(content, list) or len(content) != 2 or not isinstance(content[1], str):
        return None
    kind, source = content[0], content[1]
    match node.get("t"):
        case "Math":
            return isinstance(kind, dict) and kind.get("t") == "DisplayMath", source
        case "RawBlock" if kind in ("tex", "latex"):
            return True, source
        case "RawInline" if kind in ("tex", "latex"):
            return "\n" in source, source
        case _:
            return None


def annotated_text(text: str) -> AnnotatedText:
    """`text` with its mathematics and its raw TeX marked as constituents of the prose."""
    parts: list[ProsePart | MarkupPart] = []
    cursor = 0
    for node, start, end in sorted(pandoc_source_spans(text), key=lambda span: span[1:]):
        constituent = _tex_constituent(node)
        if constituent is None or start < cursor:
            continue
        display, source = constituent
        punctuation = _TRAILING_PUNCTUATION.search(source)
        reads_as = _PLACEHOLDER + (punctuation[1] if punctuation else "")
        if display:
            while start > cursor and text[start - 1].isspace():
                start -= 1
            while end < len(text) and text[end].isspace():
                end += 1
            reads_as = f"{' ' if start > 0 else ''}{reads_as}{' ' if end < len(text) else ''}"
        if start > cursor:
            parts.append({"text": text[cursor:start]})
        parts.append({"markup": text[start:end], "interpretAs": reads_as})
        cursor = end
    if cursor < len(text):
        parts.append({"text": text[cursor:]})
    return {"annotation": parts}


__all__ = ("AnnotatedText", "MarkupPart", "ProsePart", "annotated_text")
