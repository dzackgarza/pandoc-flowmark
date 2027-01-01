"""`flowmark-server`: Flowmark as a language server on standard input and output.

An editor keeps one server running instead of a `flowmark-lint` or `flowmark` process
for each request, as Ruff's `ruff server` replaced the process per request of `ruff-lsp`.
It answers with the standard requests of the Language Server Protocol:

- `textDocument/diagnostic`: the diagnostics of `flowmark-lint`. `Diagnostic.data` holds
  the suggestions, the machine fix and the data of the rule.
- `textDocument/codeAction`: a quick fix for each suggestion of the diagnostics in the
  request, and `source.fixAll.flowmark`, the edits of `flowmark-lint --fix`.
- `textDocument/formatting`: the edit of `flowmark`.
- `workspace/executeCommand` with `flowmark.texVocabulary`: the TeX vocabulary of a document,
  with `flowmark.annotatedText`: the document as the annotated text that LanguageTool
  checks, with its mathematics marked as constituents of the sentences, and with
  `flowmark.bibliographyKeys`: the citation keys of a bibliography file. An editor that
  keeps the diagnostics of a document finds with them which change of a bibliography
  concerns the document.

For each request it asks the editor for the settings of that document with
`workspace/configuration` (section `flowmark`, the document as `scopeUri`), as ESLint's
language server does. The settings have the keys of a Flowmark config file, the lint
context included. An editor without that request gives them once as
`initializationOptions.settings`, or with `workspace/didChangeConfiguration`.

This process holds the protocol and the open documents. The work runs in worker
processes that stay alive (`server_jobs.py`), as in Black's server `blackd`: it is Python
code that would otherwise hold up every message. `$/cancelRequest` ends the worker of the
cancelled request together with its Pandoc process, and another worker takes its place.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import multiprocessing
import os
import signal
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

from lsprotocol import types
from pebble import ProcessExpired, ProcessPool
from pygls.exceptions import JsonRpcException
from pygls.lsp.server import LanguageServer
from pygls.uris import to_fs_path
from pygls.workspace import PositionCodec, ServerTextPosition, ServerTextRange

from flowmark.annotated_text import AnnotatedText
from flowmark.lint import LintDiagnostic, Severity
from flowmark.lint_engine import Suggestion
from flowmark.server_jobs import (
    DocumentJob,
    DocumentJobError,
    annotate_document,
    fix_document,
    format_document,
    lint_document,
    list_bibliography_keys,
    start_worker,
    tex_vocabulary,
)

SETTINGS_SECTION = "flowmark"
DIAGNOSTIC_SOURCE = "Flowmark"
FIX_ALL = "source.fixAll.flowmark"
TEX_VOCABULARY_COMMAND = "flowmark.texVocabulary"
ANNOTATED_TEXT_COMMAND = "flowmark.annotatedText"
BIBLIOGRAPHY_KEYS_COMMAND = "flowmark.bibliographyKeys"

_MAX_WORKERS = 4
"""Ruff's language server uses at most four worker threads."""

_SEVERITY = {
    Severity.ERROR: types.DiagnosticSeverity.Error,
    Severity.WARNING: types.DiagnosticSeverity.Warning,
    Severity.INFO: types.DiagnosticSeverity.Information,
    Severity.HINT: types.DiagnosticSeverity.Hint,
}


def _worker_pool() -> ProcessPool:
    """
    The worker processes. Where the platform has a fork server, each worker is forked
    from a process that has already imported Flowmark, so a new one starts at once.
    """
    if "forkserver" in multiprocessing.get_all_start_methods():
        context = multiprocessing.get_context("forkserver")
        context.set_forkserver_preload(["__main__", "flowmark.server_jobs"])
    else:
        context = multiprocessing.get_context("spawn")
    return ProcessPool(
        max_workers=min(os.process_cpu_count() or 1, _MAX_WORKERS),
        initializer=start_worker,
        # Pebble's protocol names the Unix class of a pipe end, typeshed its Windows one.
        context=context,  # pyright: ignore[reportArgumentType]
    )


class FlowmarkLanguageServer(LanguageServer):
    """The protocol side of the server: the open documents, the settings and the workers."""

    def __init__(self) -> None:
        # pygls applies a partial change by the lines of `str.splitlines`, which also
        # breaks a line at characters such as U+2028 that the protocol does not count as
        # line ends. A whole-text change has no positions to get wrong.
        super().__init__(  # pyright: ignore[reportUnknownMemberType]
            "flowmark-server",
            importlib.metadata.version("flowmark"),
            text_document_sync_kind=types.TextDocumentSyncKind.Full,
        )
        self.pushed_settings: object = None
        self._workers: ProcessPool = _worker_pool()

    async def settings(self, uri: str) -> dict[str, object]:
        """The settings that the editor has for the document."""
        settings = self.pushed_settings
        workspace = self.client_capabilities.workspace
        if workspace is not None and workspace.configuration:
            answer = await self.workspace_configuration_async(types.ConfigurationParams(items=[types.ConfigurationItem(scope_uri=uri, section=SETTINGS_SECTION)]))
            settings = answer[0] if answer else None
        if settings is None:
            return {}
        if not isinstance(settings, dict):
            raise _request_failed(f"The editor settings `{SETTINGS_SECTION}` must be an object")
        return cast(dict[str, object], settings)

    async def job(self, uri: str) -> DocumentJob:
        """The document as the editor holds it now, with its settings."""
        document = self.workspace.get_text_document(uri)
        # The identifiers of the Language Server Protocol for LaTeX and for TeX.
        tex_source = document.language_id in ("latex", "tex")
        return DocumentJob(document.source, _path_of(uri), await self.settings(uri), tex_source)

    async def run[J, T](self, work: Callable[[J], T], job: J) -> T:
        """Run `work` in a worker process. A cancel of this task ends that process."""
        try:
            return await asyncio.wrap_future(self._workers.schedule(work, args=(job,)))
        except DocumentJobError as error:
            raise _request_failed(str(error)) from error
        except ProcessExpired as error:
            raise _request_failed(f"The Flowmark worker process ended with exit code {error.exitcode}") from error

    def stop_workers(self) -> None:
        self._workers.stop()
        self._workers.join()


def _request_failed(message: str) -> JsonRpcException:
    return JsonRpcException(message, code=types.LSPErrorCodes.RequestFailed.value)


def _path_of(uri: str) -> Path | None:
    path = to_fs_path(uri)
    return None if path is None else Path(path)


def _suggestion_json(suggestion: Suggestion) -> dict[str, str]:
    return {"title": suggestion.title, "replacement": suggestion.replacement}


def _lsp_diagnostic(item: LintDiagnostic, lines: list[str], codec: PositionCodec) -> types.Diagnostic:
    return types.Diagnostic(
        range=codec.range_to_client_units(
            lines,
            ServerTextRange(
                ServerTextPosition(item.line - 1, item.column - 1),
                ServerTextPosition(item.end_line - 1, item.end_column - 1),
            ),
        ),
        severity=_SEVERITY[item.severity],
        code=item.rule,
        source=DIAGNOSTIC_SOURCE,
        message=item.message,
        data={
            "suggestions": [_suggestion_json(suggestion) for suggestion in item.suggestions],
            "fix": None if item.fix is None else _suggestion_json(item.fix),
            "data": dict(item.data),
        },
    )


def _changed_lines(before: str, after: str, codec: PositionCodec) -> list[types.TextEdit]:
    """One edit from the first to the last line that differs, or none."""
    if before == after:
        return []
    old, new = before.split("\n"), after.split("\n")
    shared = min(len(old), len(new)) - 1
    head = 0
    while head < shared and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < shared - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    replacement = "\n".join(new[head : len(new) - tail])
    if tail:
        end = types.Position(len(old) - tail, 0)
        replacement += "\n"
    else:
        end = types.Position(len(old) - 1, codec.client_num_units(old[-1]))
    return [types.TextEdit(types.Range(types.Position(head, 0), end), replacement)]


def _quick_fixes(uri: str, diagnostic: types.Diagnostic) -> list[types.CodeAction]:
    data = diagnostic.data
    if diagnostic.source != DIAGNOSTIC_SOURCE or not isinstance(data, dict):
        return []
    typed = cast(dict[str, object], data)
    fix = typed.get("fix")
    suggestions = cast(list[object], typed.get("suggestions") or [])
    offered = suggestions if fix is None or fix in suggestions else [fix, *suggestions]
    return [
        types.CodeAction(
            title=suggestion["title"],
            kind=types.CodeActionKind.QuickFix,
            diagnostics=[diagnostic],
            is_preferred=suggestion == fix,
            edit=types.WorkspaceEdit(changes={uri: [types.TextEdit(diagnostic.range, suggestion["replacement"])]}),
        )
        for suggestion in cast(list[dict[str, str]], offered)
    ]


def _includes_kind(requested: Sequence[types.CodeActionKind | str], kind: str) -> bool:
    """Whether a requested kind is `kind` or one of the kinds above it."""
    return any(kind == str(item) or kind.startswith(f"{item}.") for item in requested)


def create_server() -> FlowmarkLanguageServer:
    """The server with its request handlers."""
    server = FlowmarkLanguageServer()

    @server.feature(types.INITIALIZE)
    def initialize(params: types.InitializeParams) -> None:
        options = params.initialization_options
        if isinstance(options, dict):
            server.pushed_settings = cast(dict[str, object], options).get("settings")

    @server.feature(types.WORKSPACE_DID_CHANGE_CONFIGURATION)
    def did_change_configuration(params: types.DidChangeConfigurationParams) -> None:
        settings = params.settings
        if isinstance(settings, dict):
            server.pushed_settings = cast(dict[str, object], settings).get(SETTINGS_SECTION)

    # A finding can depend on other files: bibliographies, TeX sources, link targets.
    @server.feature(
        types.TEXT_DOCUMENT_DIAGNOSTIC,
        types.DiagnosticOptions(identifier=SETTINGS_SECTION, inter_file_dependencies=True, workspace_diagnostics=False),
    )
    async def diagnostic(params: types.DocumentDiagnosticParams) -> types.RelatedFullDocumentDiagnosticReport:
        job = await server.job(params.text_document.uri)
        found = await server.run(lint_document, job)
        lines = job.text.split("\n")
        codec = server.workspace.position_codec
        return types.RelatedFullDocumentDiagnosticReport(items=[_lsp_diagnostic(item, lines, codec) for item in found])

    @server.feature(
        types.TEXT_DOCUMENT_CODE_ACTION,
        types.CodeActionOptions(code_action_kinds=[types.CodeActionKind.QuickFix, FIX_ALL]),
    )
    async def code_action(params: types.CodeActionParams) -> list[types.CodeAction]:
        uri = params.text_document.uri
        only = params.context.only
        actions: list[types.CodeAction] = []
        if only is None or _includes_kind(only, types.CodeActionKind.QuickFix.value):
            for item in params.context.diagnostics:
                actions += _quick_fixes(uri, item)
        # This one lints the document, so only a request that names its kind gets it.
        if only is not None and _includes_kind(only, FIX_ALL):
            job = await server.job(uri)
            edits = _changed_lines(job.text, await server.run(fix_document, job), server.workspace.position_codec)
            if edits:
                actions.append(types.CodeAction(title="Fix all Flowmark problems", kind=FIX_ALL, edit=types.WorkspaceEdit(changes={uri: edits})))
        return actions

    @server.feature(types.TEXT_DOCUMENT_FORMATTING)
    async def formatting(params: types.DocumentFormattingParams) -> list[types.TextEdit]:
        job = await server.job(params.text_document.uri)
        return _changed_lines(job.text, await server.run(format_document, job), server.workspace.position_codec)

    @server.command(TEX_VOCABULARY_COMMAND)
    async def vocabulary(uri: str) -> dict[str, object]:
        # The vocabulary comes from the settings alone, so the document need not be open.
        return await server.run(tex_vocabulary, DocumentJob("", _path_of(uri), await server.settings(uri)))

    @server.command(ANNOTATED_TEXT_COMMAND)
    async def annotated(uri: str) -> AnnotatedText:
        return await server.run(annotate_document, await server.job(uri))

    @server.command(BIBLIOGRAPHY_KEYS_COMMAND)
    async def keys(uri: str) -> list[str]:
        path = _path_of(uri)
        if path is None:
            raise _request_failed(f"A bibliography must be a file: {uri}")
        return await server.run(list_bibliography_keys, path)

    _ = (initialize, did_change_configuration, diagnostic, code_action, formatting, vocabulary, annotated, keys)
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="flowmark-server",
        description="Run Flowmark as a language server on standard input and output.",
    )
    parser.add_argument("--version", action="version", version=f"v{importlib.metadata.version('flowmark')}")
    parser.add_argument("--stdio", action="store_true", help="Accepted for clients that pass it; it is the only transport")
    _ = parser.parse_args(argv)

    def end(_signal: int, _frame: object) -> None:
        sys.exit(0)

    _ = signal.signal(signal.SIGTERM, end)
    server = create_server()
    try:
        server.start_io()
    finally:
        server.stop_workers()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
