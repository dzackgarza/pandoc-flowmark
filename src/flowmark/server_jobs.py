"""The work of `flowmark-server` on one document.

Each function runs in a worker process of the server (`language_server.py`), which
stays alive between requests and so keeps its imports, its indexes and its Pandoc
readings. They call the same functions as the `flowmark` and `flowmark-lint` commands.

The settings of the editor have the keys of a Flowmark config file. They override the
config file found from the document's folder, as an explicit flag does.
"""

from __future__ import annotations

import os
import signal
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from flowmark.annotated_text import AnnotatedText, annotated_text
from flowmark.bibliography import bibliography_keys
from flowmark.config import LintConfig, find_config_file, formatting_settings, load_config, load_lint_config
from flowmark.formats.options import FormatOptions, ListSpacing, markdown_options
from flowmark.lint import LintDiagnostic, LintOptions, fix_text, lint_text
from flowmark.lint_authoring import tex_context_vocabulary
from flowmark.reading_cache import forget_large_readings
from flowmark.reformat_api import reformat_text

EDITOR_SETTINGS = "editor settings"


class DocumentJobError(Exception):
    """Work that Flowmark refused, with the cause as its one argument."""


@dataclass(frozen=True)
class DocumentJob:
    """One document as the editor holds it."""

    text: str
    path: Path | None
    """The file of the document; None for a text that has none, such as `untitled:1`."""
    settings: Mapping[str, object]
    tex_source: bool = False
    """Whether the editor opened the document as LaTeX."""

    def _config_file(self) -> Path | None:
        return find_config_file(Path.cwd() if self.path is None else self.path.parent)

    def lint_options(self) -> LintOptions:
        config_file = self._config_file()
        config = LintConfig() if config_file is None else load_lint_config(config_file)
        return LintOptions.from_config(config.overridden_by(LintConfig.from_table(self.settings, EDITOR_SETTINGS)))

    def format_options(self) -> FormatOptions:
        config_file = self._config_file()
        config = {} if config_file is None else load_config(config_file)
        config |= formatting_settings(self.settings, EDITOR_SETTINGS)
        width = config.get("width")
        return markdown_options(
            semantic=config.get("semantic") is not False,
            width=width if isinstance(width, int) else None,
            cleanups=config.get("cleanups") is True,
            smartquotes=config.get("smartquotes") is True,
            ellipses=config.get("ellipses") is True,
            list_spacing=ListSpacing(config.get("list_spacing", ListSpacing.loose)),
        )


def start_worker() -> None:
    """
    Prepare a new worker process.

    The server ends a worker whose request was cancelled with SIGTERM. The worker leads
    a process group of its own, so that its Pandoc process ends with it. Its standard
    output is the server's protocol stream, so what a lint plugin prints goes to stderr.
    """
    _ = os.dup2(2, 1)
    if not hasattr(os, "setpgid"):
        return
    os.setpgid(0, 0)

    def end(_signal: int, _frame: object) -> None:
        _ = signal.signal(signal.SIGTERM, signal.SIG_IGN)
        os.killpg(0, signal.SIGTERM)
        os._exit(128 + signal.SIGTERM)

    _ = signal.signal(signal.SIGTERM, end)


# A refusal: an unreadable or wrong config, an unknown rule or plugin, no Pandoc
# reader, a document that the formatter must not change.
_REFUSALS = (ValueError, RuntimeError, OSError, ImportError)


@contextmanager
def _job() -> Generator[None]:
    """One job of a worker: a refusal becomes its answer, and the worker stays small."""
    try:
        yield
    except _REFUSALS as error:
        raise DocumentJobError(str(error) or type(error).__name__) from error
    finally:
        forget_large_readings()


@_job()
def lint_document(job: DocumentJob) -> list[LintDiagnostic]:
    """The diagnostics of `flowmark-lint` for the document."""
    return lint_text(job.text, job.lint_options(), source_path=job.path, tex_source=job.tex_source)


@_job()
def fix_document(job: DocumentJob) -> str:
    """The document after `flowmark-lint --fix`. No rule that checks LaTeX has a fix."""
    if job.tex_source:
        return job.text
    return fix_text(job.text, job.lint_options(), source_path=job.path).text


@_job()
def format_document(job: DocumentJob) -> str:
    """The document after `flowmark`."""
    if job.tex_source:
        raise ValueError("Flowmark formats Markdown, and this document is LaTeX")
    return reformat_text(job.text, job.format_options(), "input" if job.path is None else job.path.name)


@_job()
def tex_vocabulary(job: DocumentJob) -> dict[str, object]:
    """The answer of `flowmark-lint --tex-vocabulary --format json` for the document."""
    tex = job.lint_options().context.get("tex", {})
    if not isinstance(tex, dict):
        raise ValueError("The `tex` lint context must be an object")
    return tex_context_vocabulary(cast(dict[str, object], tex), job.path).to_json()


@_job()
def annotate_document(job: DocumentJob) -> AnnotatedText:
    """The document as a grammar checker reads it."""
    return annotated_text(job.text)


@_job()
def list_bibliography_keys(path: Path) -> list[str]:
    """The keys against which the lint checks the citations of a document with this bibliography."""
    return sorted(bibliography_keys(path))


__all__ = (
    "DocumentJob",
    "DocumentJobError",
    "annotate_document",
    "fix_document",
    "format_document",
    "lint_document",
    "list_bibliography_keys",
    "start_worker",
    "tex_vocabulary",
)
