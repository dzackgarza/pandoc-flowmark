"""Real-reader regression for upstream Pandoc #1735 and #11687."""

from __future__ import annotations

import errno
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from flowmark.lint import LintOptions, Severity, lint_text
from flowmark.pandoc_dialect import PANDOC_FORMAT, PANDOC_LINT_FORMAT
from flowmark.pandoc_reader import (
    PandocResourceError,
    pandoc_executable,
    read_source_ast,
    run_pandoc_reader,
)

PATHOLOGICAL = "[a*b] " * 48 + "\n"
NESTED = "[" * 48 + "a*b" + "]" * 48 + "\n"


def test_resource_failure_is_a_document_diagnostic() -> None:
    start = time.monotonic()
    findings = lint_text(PATHOLOGICAL, LintOptions(rules={"pandoc/parse-error": "off"}))
    assert time.monotonic() - start < 25
    assert len(findings) == 1
    assert findings[0].rule == "pandoc/parse-error"
    assert findings[0].severity == Severity.ERROR
    assert "limit" in findings[0].message.casefold()
    assert findings[0].fix is None


def test_memory_limit_uses_the_real_reader() -> None:
    with pytest.raises(PandocResourceError, match="32 MiB.*heap"):
        run_pandoc_reader(
            pandoc_executable(),
            PANDOC_LINT_FORMAT,
            NESTED,
            timeout_seconds=20,
            heap_limit_mib=32,
        )


def _recording_reader(tmp_path: Path) -> tuple[Path, Path]:
    """Record the real reader PID, replacing the launcher with Pandoc via exec."""
    marker = tmp_path / "reader.pid"
    launcher = tmp_path / "pandoc-recording"
    pending = marker.with_suffix(".tmp")
    launcher.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$$\" > {shlex.quote(str(pending))}\n"
        f"mv {shlex.quote(str(pending))} {shlex.quote(str(marker))}\n"
        f'exec {shlex.quote(pandoc_executable())} "$@"\n'
    )
    launcher.chmod(0o755)
    return launcher, marker


def test_timeout_reaps_source_position_reader(tmp_path: Path) -> None:
    launcher, marker = _recording_reader(tmp_path)
    with pytest.raises(PandocResourceError, match="limit"):
        read_source_ast(NESTED, str(launcher))
    pid = int(marker.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_editor_cancellation_reaches_native_reader(tmp_path: Path) -> None:
    launcher, marker = _recording_reader(tmp_path)
    source = tmp_path / "input.md"
    source.write_text(PATHOLOGICAL)
    env = {**os.environ, "FLOWMARK_PANDOC": str(launcher)}
    with source.open() as stdin:
        with subprocess.Popen(
            [sys.executable, "-m", "flowmark.lint_cli", "--no-config", "-"],
            stdin=stdin,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        ) as process:
            pid = None
            try:
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                pid = int(marker.read_text())
                executable = Path(pandoc_executable()).resolve()
                while time.monotonic() < deadline:
                    if Path(f"/proc/{pid}/exe").resolve() == executable:
                        break
                    time.sleep(0.02)
                assert Path(f"/proc/{pid}/exe").resolve() == executable
                assert os.getpgid(pid) == process.pid
                os.killpg(process.pid, signal.SIGTERM)
                assert process.wait(timeout=5) == -signal.SIGTERM
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                if pid is not None and process.returncode != -signal.SIGTERM:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError as error:
                        assert error.errno == errno.ESRCH
    deadline = time.monotonic() + 5
    while True:
        status = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        ).stdout.strip()
        if not status or status.startswith("Z"):
            break
        assert time.monotonic() < deadline, f"Pandoc reader {pid} survived cancellation"
        time.sleep(0.02)


def test_ordinary_source_positions_are_unchanged() -> None:
    source = "# Heading\n\nA [link](https://example.org) and $x^2$.\n"
    pandoc = pandoc_executable()
    unbounded = subprocess.run(
        [pandoc, "-f", PANDOC_FORMAT + "+sourcepos", "-t", "json"],
        input=source,
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    bounded = run_pandoc_reader(pandoc, PANDOC_FORMAT + "+sourcepos", source)
    assert bounded.returncode == 0
    assert json.loads(bounded.stdout) == json.loads(unbounded.stdout)
    assert read_source_ast(source, pandoc)


def test_cli_reports_failed_file_and_continues(tmp_path: Path) -> None:
    bad = tmp_path / "bad.md"
    good = tmp_path / "good.md"
    bad.write_text(PATHOLOGICAL)
    good.write_text("An ordinary paragraph.\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "flowmark.lint_cli",
            "--no-config",
            "--format",
            "json",
            "--fix",
            str(bad),
            str(good),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=28,
    )
    assert result.returncode == 1, result.stderr
    files = json.loads(result.stdout)["files"]
    assert len(files) == 2
    assert files[0]["path"] == str(bad)
    assert files[0]["fixes"] == 0
    assert files[0]["diagnostics"][0]["rule"] == "pandoc/parse-error"
    assert files[0]["diagnostics"][0]["severity"] == "error"
    assert files[1]["path"] == str(good)
    assert files[1]["diagnostics"] == []
    assert bad.read_text() == PATHOLOGICAL
