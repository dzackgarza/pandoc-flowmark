"""Ordered indexes over source offsets.

A rule asks where an offset stands (its line, the spans around it) once for each
construct that it finds. These indexes answer by binary search in positions sorted
once, as rust-analyzer's `LineIndex` does for lines, so an answer costs the same
in a page and in a book.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable


class LineIndex:
    """The lines of one text: offsets to 1-based points and back."""

    def __init__(self, text: str) -> None:
        self._text: str = text
        self._starts: list[int] = [0, *(match.end() for match in re.finditer("\n", text))]

    def line(self, offset: int) -> int:
        return bisect_right(self._starts, offset)

    def point(self, offset: int) -> tuple[int, int]:
        """The 1-based line and column of an offset, clamped to the text."""
        offset = min(max(offset, 0), len(self._text))
        line = self.line(offset)
        return line, offset - self._starts[line - 1] + 1

    def offset(self, line: int, column: int) -> int:
        """The offset of a 1-based point, clamped to the lines and to the end of its line."""
        index = max(0, min(len(self._starts) - 1, line - 1))
        start = self._starts[index]
        end = self._starts[index + 1] - 1 if index + 1 < len(self._starts) else len(self._text)
        while end > start and self._text[end - 1] == "\r":
            end -= 1
        return min(end, start + max(0, column - 1))


class SpanIndex:
    """Half-open source spans, asked whether one of them holds or meets a place."""

    def __init__(self, spans: Iterable[tuple[int, int]]) -> None:
        self._starts: list[int] = []
        self._reach: list[int] = []
        reach = -1
        for start, end in sorted(spans):
            reach = max(reach, end)
            self._starts.append(start)
            self._reach.append(reach)

    def _reached_by(self, count: int) -> int:
        """The furthest end among the first `count` spans."""
        return self._reach[count - 1] if count else -1

    def holds(self, offset: int) -> bool:
        """Whether a span starts at or before `offset` and ends after it."""
        return self._reached_by(bisect_right(self._starts, offset)) > offset

    def surrounds(self, offset: int) -> bool:
        """Whether a span starts before `offset` and ends after it."""
        return self._reached_by(bisect_left(self._starts, offset)) > offset

    def meets(self, start: int, end: int) -> bool:
        """Whether a span has a character in common with `start:end`."""
        return self._reached_by(bisect_left(self._starts, end)) > start


class BoundaryIndex:
    """The offsets of the delimiters that end a stretch of text, such as a clause."""

    def __init__(self, text: str, delimiter: str) -> None:
        matches = list(re.finditer(delimiter, text))
        self._length: int = len(text)
        self._starts: list[int] = [match.start() for match in matches]
        self._ends: list[int] = [match.end() for match in matches]

    def around(self, start: int, end: int) -> tuple[int, int]:
        """The stretch between the last delimiter before `start` and the first one from `end`."""
        before = bisect_right(self._ends, start)
        after = bisect_left(self._starts, end)
        return (self._ends[before - 1] if before else 0, self._starts[after] if after < len(self._starts) else self._length)


__all__ = ("BoundaryIndex", "LineIndex", "SpanIndex")
