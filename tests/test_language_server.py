"""
`flowmark-server` as an editor uses it: each test starts the installed command and
speaks the Language Server Protocol to it.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast

import pytest
from lsprotocol import types
from pygls.exceptions import JsonRpcException
from pygls.lsp.client import LanguageClient

from flowmark.lint import LintOptions, lint_text

SERVER = str(Path(sys.executable).with_name("flowmark-server"))
UNKNOWN_COMMAND = "# Title\n\nLet 𝔛 be $\\nosuchcommand$.\n"


class Editor:
    """A client that has one document and one set of settings."""

    def __init__(self, client: LanguageClient, path: Path) -> None:
        self.client: LanguageClient = client
        self.uri: str = path.as_uri()
        self.settings: object = {}
        self.asked: list[types.ConfigurationItem] = []

    @property
    def document(self) -> types.TextDocumentIdentifier:
        return types.TextDocumentIdentifier(self.uri)

    def open(self, text: str, language: str = "markdown") -> None:
        self.client.text_document_did_open(types.DidOpenTextDocumentParams(types.TextDocumentItem(self.uri, language, 1, text)))

    async def diagnostics(self) -> list[types.Diagnostic]:
        report = await self.client.text_document_diagnostic_async(types.DocumentDiagnosticParams(self.document))
        assert isinstance(report, types.RelatedFullDocumentDiagnosticReport)
        return list(report.items)

    async def actions(self, diagnostics: list[types.Diagnostic], only: list[str] | None = None) -> list[types.CodeAction]:
        everything = types.Range(types.Position(0, 0), types.Position(99, 0))
        found = await self.client.text_document_code_action_async(
            types.CodeActionParams(self.document, everything, types.CodeActionContext(diagnostics, only)),
        )
        assert found is not None
        return [action for action in found if isinstance(action, types.CodeAction)]


@asynccontextmanager
async def _editor(path: Path, env: dict[str, str] | None = None) -> AsyncGenerator[Editor]:
    client = LanguageClient("test-editor", "1")
    editor = Editor(client, path)

    @client.feature(types.WORKSPACE_CONFIGURATION)
    def configuration(params: types.ConfigurationParams) -> list[object]:
        editor.asked.extend(params.items)
        return [editor.settings for _ in params.items]

    _ = configuration
    await client.start_io(SERVER, env=os.environ | (env or {}))  # pyright: ignore[reportUnknownMemberType]
    capabilities = types.ClientCapabilities(workspace=types.WorkspaceClientCapabilities(configuration=True))
    await client.initialize_async(types.InitializeParams(capabilities, process_id=os.getpid()))
    client.initialized(types.InitializedParams())
    try:
        yield editor
    finally:
        await client.shutdown_async(None)
        client.exit(None)
        await client.stop()


def _run(path: Path, session: Callable[[Editor], Awaitable[None]], env: dict[str, str] | None = None) -> None:
    async def run() -> None:
        async with asyncio.timeout(60), _editor(path, env) as editor:
            await session(editor)

    asyncio.run(run())


def _data(diagnostic: types.Diagnostic) -> dict[str, object]:
    assert isinstance(diagnostic.data, dict)
    return cast("dict[str, object]", diagnostic.data)


def _apply(text: str, edits: list[types.TextEdit]) -> str:
    """`text`, all of it in the basic plane, after at most one edit."""
    for edit in edits:
        starts = [0]
        for line in text.split("\n"):
            starts.append(starts[-1] + len(line) + 1)
        first, last = edit.range.start, edit.range.end
        text = text[: starts[first.line] + first.character] + edit.new_text + text[starts[last.line] + last.character :]
    return text


def test_a_document_gets_the_diagnostics_of_the_linter_in_editor_positions(tmp_path: Path) -> None:
    path = tmp_path / "note.md"

    async def session(editor: Editor) -> None:
        editor.open(UNKNOWN_COMMAND)
        found = await editor.diagnostics()
        expected = lint_text(UNKNOWN_COMMAND, LintOptions(), source_path=path)
        assert [(item.code, item.message) for item in found] == [(item.rule, item.message) for item in expected]
        unknown = next(item for item in found if item.code == "tex/unknown-command")
        # `𝔛` is one character for Flowmark and two UTF-16 units for the editor.
        assert unknown.range.start == types.Position(2, len("Let 𝔛 be $") + 1)
        assert unknown.source == "Flowmark"
        assert (_data(unknown)["suggestions"], _data(unknown)["fix"]) == ([], None)

    _run(path, session)


def test_a_text_without_a_file_is_linted_and_formatted(tmp_path: Path) -> None:
    async def session(editor: Editor) -> None:
        editor.uri = "untitled:Untitled-1"
        editor.open(UNKNOWN_COMMAND + "\n\n\nEnd.\n")
        assert "tex/unknown-command" in [item.code for item in await editor.diagnostics()]
        edits = await editor.client.text_document_formatting_async(
            types.DocumentFormattingParams(editor.document, types.FormattingOptions(4, True)),
        )
        assert edits is not None
        assert len(edits) == 1

    _run(tmp_path / "unused.md", session)


def test_a_change_of_the_document_or_the_settings_changes_the_next_answer(tmp_path: Path) -> None:
    async def session(editor: Editor) -> None:
        editor.open(UNKNOWN_COMMAND)
        assert "tex/unknown-command" in [item.code for item in await editor.diagnostics()]

        editor.settings = {"lint": {"max-line-length": 5, "rules": {"tex/unknown-command": "off"}}}
        codes = [item.code for item in await editor.diagnostics()]
        assert "tex/unknown-command" not in codes
        assert "style/line-length" in codes
        assert (editor.asked[-1].scope_uri, editor.asked[-1].section) == (editor.uri, "flowmark")

        editor.settings = {}
        editor.client.text_document_did_change(
            types.DidChangeTextDocumentParams(
                types.VersionedTextDocumentIdentifier(2, editor.uri),
                [types.TextDocumentContentChangeWholeDocument("# Title\n\nPlain.\n")],
            )
        )
        assert await editor.diagnostics() == []

    _run(tmp_path / "note.md", session)


def test_editor_settings_override_the_config_file_of_the_document(tmp_path: Path) -> None:
    (tmp_path / "flowmark.toml").write_text('semantic = false\nwidth = 30\n[lint.rules]\n"tex/unknown-command" = "off"\n[lint]\nmax-line-length = 5\n')
    text = "One sentence that is long. Another one.\n"

    async def session(editor: Editor) -> None:
        editor.open(UNKNOWN_COMMAND)
        editor.settings = {"lint": {"rules": {"tex/unknown-command": "error"}}}
        severities = {item.code: item.severity for item in await editor.diagnostics()}
        assert severities["tex/unknown-command"] == types.DiagnosticSeverity.Error
        assert "style/line-length" in severities

        editor.open(text)
        editor.settings = {"semantic": True, "width": 0}
        edits = await editor.client.text_document_formatting_async(types.DocumentFormattingParams(editor.document, types.FormattingOptions(4, True)))
        assert edits is not None
        assert _apply(text, list(edits)) == "One sentence that is long.\nAnother one.\n"

    _run(tmp_path / "note.md", session)


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"lint": {"rules": {"no/such-rule": "off"}}}, "no/such-rule"),
        ({"lint": {"nonsense": 1}}, "editor settings: unknown lint key 'nonsense'"),
        ([1], "must be an object"),
    ],
)
def test_a_refusal_answers_the_request_and_the_server_goes_on(tmp_path: Path, settings: object, message: str) -> None:
    async def session(editor: Editor) -> None:
        editor.open("# Title\n")
        editor.settings = settings
        with pytest.raises(JsonRpcException) as refused:
            _ = await editor.diagnostics()
        assert refused.value.code == types.LSPErrorCodes.RequestFailed
        assert message in refused.value.message
        editor.settings = {}
        assert await editor.diagnostics() == []

    _run(tmp_path / "note.md", session)


def test_a_latex_document_is_not_read_as_markdown(tmp_path: Path) -> None:
    text = "\\section{A}  * One\nSee \\ref{gone}. $\\nosuchcommand$\n"
    start = text.index("gone")
    references = {
        "resolutions": {"gone": {"status": "missing"}},
        "snapshot": {"occurrences": [{"key": "gone", "wrapper": {"before": "", "after": ""}, "range": {"from": start, "to": start + 4}}]},
    }

    async def session(editor: Editor) -> None:
        editor.open(text, "latex")
        editor.settings = {"lint": {"context": {"references": references}}}
        found = await editor.diagnostics()
        assert [(item.code, item.range.start) for item in found] == [("reference/missing-workspace-definition", types.Position(1, len("See \\ref{")))]
        with pytest.raises(JsonRpcException, match="Flowmark formats Markdown"):
            _ = await editor.client.text_document_formatting_async(
                types.DocumentFormattingParams(editor.document, types.FormattingOptions(4, True)),
            )

    _run(tmp_path / "note.tex", session)


def test_formatting_changes_only_the_lines_that_differ(tmp_path: Path) -> None:
    text = "# Title\n\nFirst sentence. Second sentence.\n\nLast paragraph.\n"

    async def session(editor: Editor) -> None:
        editor.open(text)
        edits = await editor.client.text_document_formatting_async(types.DocumentFormattingParams(editor.document, types.FormattingOptions(4, True)))
        assert edits is not None
        assert [edit.range for edit in edits] == [types.Range(types.Position(2, 0), types.Position(3, 0))]
        assert _apply(text, list(edits)) == "# Title\n\nFirst sentence.\nSecond sentence.\n\nLast paragraph.\n"

    _run(tmp_path / "note.md", session)


def test_fixes_are_code_actions(tmp_path: Path) -> None:
    text = "# Title\n\nHere $sin(x) + cos(x)$ is it.\n"

    async def session(editor: Editor) -> None:
        editor.open(text)
        found = [item for item in await editor.diagnostics() if _data(item)["fix"] is not None]
        assert len(found) == 2
        quick = await editor.actions(found)
        assert [action.kind for action in quick if action.is_preferred] == [types.CodeActionKind.QuickFix] * 2
        everything = await editor.actions([], ["source.fixAll"])
        assert [action.kind for action in everything] == ["source.fixAll.flowmark"]
        edit = everything[0].edit
        assert edit is not None and edit.changes is not None
        assert _apply(text, list(edit.changes[editor.uri])) == "# Title\n\nHere $\\sin(x) + \\cos(x)$ is it.\n"

    _run(tmp_path / "note.md", session)


def test_the_tex_vocabulary_is_a_command(tmp_path: Path) -> None:
    async def session(editor: Editor) -> None:
        editor.settings = {"lint": {"context": {"tex": {"packages": ["tikz-cd"]}}}}
        answer = await editor.client.workspace_execute_command_async(types.ExecuteCommandParams("flowmark.texVocabulary", [editor.uri]))
        vocabulary = json.loads(json.dumps(answer, default=vars))
        assert Path(vocabulary["index"]).is_file()
        assert "tikz-cd" in vocabulary["packages"]

    _run(tmp_path / "note.md", session)


def test_the_annotated_text_is_a_command(tmp_path: Path) -> None:
    async def session(editor: Editor) -> None:
        editor.open("Let $x$ be 𝔛.\n")
        answer = await editor.client.workspace_execute_command_async(types.ExecuteCommandParams("flowmark.annotatedText", [editor.uri]))
        assert json.loads(json.dumps(answer, default=vars)) == {
            "annotation": [{"text": "Let "}, {"markup": "$x$", "interpretAs": "X"}, {"text": " be 𝔛.\n"}],
        }

    _run(tmp_path / "note.md", session)


def test_the_keys_of_a_bibliography_are_a_command(tmp_path: Path) -> None:
    library = tmp_path / "library.bib"

    async def keys(editor: Editor) -> object:
        return await editor.client.workspace_execute_command_async(types.ExecuteCommandParams("flowmark.bibliographyKeys", [library.as_uri()]))

    async def session(editor: Editor) -> None:
        with pytest.raises(JsonRpcException):
            _ = await keys(editor)
        library.write_text("@book{Nikulin80, title={Forms}}\n@book{Conway99, title={Packings}}\n")
        assert await keys(editor) == ["Conway99", "Nikulin80"]

    _run(tmp_path / "note.md", session)


def test_what_a_plugin_prints_stays_out_of_the_protocol(tmp_path: Path) -> None:
    plugin = tmp_path / "noisy.py"
    plugin.write_text("def register_lint_rules(registry):\n    print('noise', flush=True)\n")

    async def session(editor: Editor) -> None:
        editor.open("# Title\n")
        editor.settings = {"lint": {"plugins": [str(plugin)]}}
        assert await editor.diagnostics() == []

    _run(tmp_path / "note.md", session)


@pytest.mark.skipif(os.name != "posix", reason="process groups are a POSIX facility")
def test_a_cancel_ends_the_reader_of_that_request(tmp_path: Path) -> None:
    """The reader hangs on one document only, so the next request shows a fresh worker."""
    reader = shutil.which(os.environ.get("FLOWMARK_PANDOC", "pandoc-flowmark"))
    assert reader is not None
    pid_file = tmp_path / "reader.pid"
    slow = tmp_path / "slow-reader"
    slow.write_text(
        "#!/bin/sh\n"
        + "input=$(cat; echo .); input=${input%.}\n"
        + f'case "$input" in *HANG*) echo $$ > "{pid_file}.new"; mv "{pid_file}.new" "{pid_file}"; exec sleep 600;; esac\n'
        + f'printf %s "$input" | "{reader}" "$@"\n'
    )
    slow.chmod(0o755)

    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    async def session(editor: Editor) -> None:
        editor.open("HANG\n")
        request = asyncio.ensure_future(editor.diagnostics())
        while not pid_file.exists():
            await asyncio.sleep(0.01)
        pid = int(pid_file.read_text())
        assert alive(pid)
        (message_id,) = editor.client.protocol._request_futures  # pyright: ignore[reportPrivateUsage]
        editor.client.cancel_request(types.CancelParams(message_id))
        with pytest.raises(JsonRpcException) as cancelled:
            _ = await request
        assert cancelled.value.code == types.LSPErrorCodes.RequestCancelled
        while alive(pid):
            await asyncio.sleep(0.01)
        editor.open("# Title\n")
        assert await editor.diagnostics() == []

    _run(tmp_path / "note.md", session, {"FLOWMARK_PANDOC": str(slow)})
