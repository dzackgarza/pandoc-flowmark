"""Run-scoped dependency reporting for lint inputs and filesystem searches.

Extensions can use the same record functions before reading or probing their
own data. Outside a dependency-reporting run the functions are identities.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class LintDependencies:
    """Paths and search descriptors used by one invocation of the linter."""

    paths: set[str] = field(default_factory=set)
    trees: set[str] = field(default_factory=set)
    globs: set[str] = field(default_factory=set)
    path_globs: set[tuple[str, str]] = field(default_factory=set)

    def write(self, destination: Path) -> None:
        """Write deterministic, versioned JSON independently of diagnostics."""
        _ = destination.write_text(
            json.dumps(
                {
                    "version": 1,
                    "paths": sorted(self.paths),
                    "trees": sorted(self.trees),
                    "globs": sorted(self.globs),
                    "path_globs": [{"root": root, "pattern": pattern} for root, pattern in sorted(self.path_globs)],
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )


_active_dependencies: ContextVar[LintDependencies | None] = ContextVar("flowmark_lint_dependencies", default=None)


@contextmanager
def collect_dependencies() -> Iterator[LintDependencies]:
    """Collect dependencies without sharing state between invocations."""
    dependencies = LintDependencies()
    token = _active_dependencies.set(dependencies)
    try:
        yield dependencies
    finally:
        _active_dependencies.reset(token)


def record_path(path: Path) -> Path:
    """Record a path before any read or existence probe, including misses."""
    dependencies = _active_dependencies.get()
    if dependencies is not None:
        dependencies.paths.add(str(path.absolute()))
    return path


def record_tree(root: Path) -> Path:
    """Record a recursive search root, even when it does not yet exist."""
    dependencies = _active_dependencies.get()
    if dependencies is not None:
        dependencies.trees.add(str(root.absolute()))
    return record_path(root)


def record_glob(pattern: Path) -> Path:
    """Record a pattern evaluated by glob.glob(..., recursive=True)."""
    dependencies = _active_dependencies.get()
    if dependencies is not None:
        dependencies.globs.add(str(pattern.absolute()))
    return pattern


def record_path_glob(root: Path, pattern: str) -> None:
    """Record a search evaluated by root.glob(pattern)."""
    dependencies = _active_dependencies.get()
    if dependencies is not None:
        dependencies.path_globs.add((str(root.absolute()), pattern))
