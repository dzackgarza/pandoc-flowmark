"""The annotated text that a grammar checker reads."""

from __future__ import annotations

import pytest

from flowmark.annotated_text import annotated_text


def _source(text: str) -> str:
    return "".join(part["text"] if "text" in part else part["markup"] for part in annotated_text(text)["annotation"])


def _prose(text: str) -> str:
    """What the checker reads."""
    return "".join(part["text"] if "text" in part else part.get("interpretAs", "") for part in annotated_text(text)["annotation"])


@pytest.mark.parametrize(
    ("text", "prose"),
    [
        ("No mathematics here.\n", "No mathematics here.\n"),
        ("A pair $(Y,C)$ and \\(z\\).\n", "A pair X and X.\n"),
        # The sentence goes on across the display, whose comma belongs to it.
        ("The lattice is\n\n$$\n\\eta^\\perp,\n$$\n\nwhich is even.\n", "The lattice is X, which is even.\n"),
        ("So\n\\[ x = y. \\]\nHence it holds.\n", "So X. Hence it holds.\n"),
        ("We have\n\n\\begin{align*}\na &= b.\n\\end{align*}\n\nDone.\n", "We have X. Done.\n"),
        ("See \\cref{thm:a} and `$x$`.\n", "See X and `$x$`.\n"),
        ("$$x$$\n\nIt starts and ends with one: $$y$$\n", "X It starts and ends with one: X"),
        ("$x$ 𝔛 $y$\n", "X 𝔛 X\n"),
        # The reader has no source positions inside metadata.
        ("---\ntitle: 'A $x$ b'\n---\n\nLet $y$.\n", "---\ntitle: 'A $x$ b'\n---\n\nLet X.\n"),
        ("", ""),
    ],
)
def test_mathematics_reads_as_a_constituent(text: str, prose: str) -> None:
    assert _prose(text) == prose
    assert _source(text) == text
