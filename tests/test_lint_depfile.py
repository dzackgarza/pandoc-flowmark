"""Dependency manifests describe inputs of the real lint CLI, including misses."""

from __future__ import annotations

import glob
import json
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from flowmark.lint_cli import main


def test_depfile_reports_reads_and_missing_paths(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / "project"
    project.mkdir()
    document = project / "doc.md"
    document.write_text("[target](target.md#heading) [missing](absent.md)\n\n\\includegraphics{image.png}\n\n$\\ProjectMacro$\n\nSee [@Ref].\n")
    target = project / "target.md"
    target.write_text("# Heading\n")
    image = project / "image.png"
    image.write_bytes(b"image")
    macro_dir = project / "macros"
    macro_dir.mkdir()
    macro = macro_dir / "defs.tex"
    macro.write_text("\\newcommand{\\ProjectMacro}{\\mathbb{P}}\n")
    bib = project / "references.bib"
    bib.write_text("@book{Ref, title={Title}}\n")
    config = tmp_path / "flowmark.toml"
    config.write_text('[lint.context.tex]\nmacro_sources = ["macros"]\n')
    context = tmp_path / "context.json"
    context.write_text(json.dumps({"references": {"bibliographies": [str(bib)]}}))
    depfile = tmp_path / "deps.json"
    argv = [
        "--format",
        "json",
        "--no-discover-plugins",
        "--context",
        str(context),
        str(document),
    ]
    assert main(argv) == 1
    before = json.loads(capsys.readouterr().out)
    assert main(["--depfile", str(depfile), *argv]) == 1
    assert json.loads(capsys.readouterr().out) == before
    report = json.loads(depfile.read_text())
    assert report["version"] == 1
    paths = report["paths"]
    assert paths == sorted(set(paths))
    assert {
        str(path)
        for path in (
            document,
            target,
            image,
            project / "absent.md",
            config,
            context,
            macro,
            bib,
            project / ".flowmark.toml",
            tmp_path / ".flowmark.toml",
        )
    } <= set(paths)
    assert str(macro_dir) in report["trees"]
    assert str(depfile) not in paths


def _stamp(
    report: dict[str, object],
) -> tuple[tuple[str, int, int] | tuple[str, None, None], ...]:
    """A cache consumer re-evaluates every tree and glob, not just root mtimes."""
    paths = set(cast(list[str], report["paths"]))
    for root in cast(list[str], report["trees"]):
        paths.add(root)
        paths.update(str(path) for path in Path(root).rglob("*"))
    for pattern in cast(list[str], report["globs"]):
        paths.update(glob.glob(pattern, recursive=True))
    for search in cast(list[dict[str, str]], report["path_globs"]):
        paths.update(str(path) for path in Path(search["root"]).glob(search["pattern"]))
    stamps: list[tuple[str, int, int] | tuple[str, None, None]] = []
    for raw in sorted(paths):
        try:
            stat = Path(raw).stat()
        except FileNotFoundError:
            stamps.append((raw, None, None))
        else:
            stamps.append((raw, stat.st_mtime_ns, stat.st_size))
    return tuple(stamps)


@pytest.mark.parametrize("initial_subdirectory", [None, "new"])
def test_depfile_detects_recursive_resource_creation_and_removal(initial_subdirectory: str | None, tmp_path: Path) -> None:
    root = tmp_path / "texmf"
    source = tmp_path / "paper.md"
    depfile = tmp_path / "dependencies.json"
    context = tmp_path / "context.json"
    context.write_text(
        json.dumps(
            {
                "tex": {
                    "home_directory": str(tmp_path / "empty-home"),
                    "texinputs": str(root) + "//",
                }
            }
        )
    )
    text = "\\input{example}\n"
    if initial_subdirectory is not None:
        (root / initial_subdirectory).mkdir(parents=True)
    root_mtime = root.stat().st_mtime_ns if root.exists() else None

    def run() -> tuple[set[str], dict[str, object]]:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "flowmark.lint_cli",
                "--no-config",
                "--no-discover-plugins",
                "--format",
                "json",
                "--exit-zero",
                "--source-path",
                str(source),
                "--context",
                str(context),
                "--depfile",
                str(depfile),
                "-",
            ],
            input=text,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        rules = {diagnostic["rule"] for diagnostic in payload["files"][0]["diagnostics"]}
        return rules, cast(dict[str, object], json.loads(depfile.read_text()))

    missing, report = run()
    assert "tex/missing-resource" in missing
    assert str(root) in cast(list[str], report["trees"])
    assert str(root / "example.tex") in cast(list[str], report["paths"])
    assert str(source) not in cast(list[str], report["paths"])
    before = _stamp(report)
    nested = root / "new" / "subdir" / "example.tex"
    nested.parent.mkdir(parents=True)
    nested.write_text("Content")
    if root_mtime is not None:
        assert root.stat().st_mtime_ns == root_mtime
    assert _stamp(report) != before
    found, current = run()
    assert "tex/missing-resource" not in found
    assert str(nested) in cast(list[str], current["paths"])
    with_file = _stamp(current)
    nested.unlink()
    assert _stamp(current) != with_file
    assert "tex/missing-resource" in run()[0]


def test_depfile_globbed_macro_sources(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "doc.md"
    source.write_text("$\\CustomMacro$\n")
    context = tmp_path / "context.json"
    pattern = str(tmp_path / "macros" / "**" / "*.tex")
    context.write_text(json.dumps({"tex": {"macro_sources": [pattern]}}))
    depfile = tmp_path / "deps.json"
    argv = [
        "--no-config",
        "--no-discover-plugins",
        "--format",
        "json",
        "--exit-zero",
        "--context",
        str(context),
        "--depfile",
        str(depfile),
        str(source),
    ]
    assert main(argv) == 0
    assert any(d["rule"] == "tex/unknown-command" for d in json.loads(capsys.readouterr().out)["files"][0]["diagnostics"])
    report = json.loads(depfile.read_text())
    assert pattern in report["globs"]
    before = _stamp(report)
    macro = tmp_path / "macros" / "subdir" / "new.tex"
    macro.parent.mkdir(parents=True)
    macro.write_text("\\newcommand{\\CustomMacro}{X}\n")
    assert _stamp(report) != before
    assert main(argv) == 0
    assert not any(d["rule"] == "tex/unknown-command" for d in json.loads(capsys.readouterr().out)["files"][0]["diagnostics"])
    assert str(macro) in json.loads(depfile.read_text())["paths"]


def test_depfile_directory_discovery_and_ignore_creation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "docs"
    root.mkdir()
    first = root / "one.md"
    first.write_text("Text.\n")
    depfile = tmp_path / "deps.json"
    args = [
        "--no-config",
        "--no-discover-plugins",
        "--format",
        "json",
        "--exit-zero",
        "--depfile",
        str(depfile),
    ]
    assert main([*args, str(root)]) == 0
    assert len(json.loads(capsys.readouterr().out)["files"]) == 1
    report = json.loads(depfile.read_text())
    assert str(root) in report["trees"]
    assert str(root / ".gitignore") in report["paths"]
    assert str(root / ".flowmarkignore") in report["paths"]
    before = _stamp(report)
    second = root / "two.md"
    second.write_text("Text.\n")
    assert _stamp(report) != before
    assert main([*args, str(root)]) == 0
    assert len(json.loads(capsys.readouterr().out)["files"]) == 2
    report = json.loads(depfile.read_text())
    assert {str(first), str(second)} <= set(report["paths"])
    before = _stamp(report)
    (root / ".gitignore").write_text("two.md\n")
    assert _stamp(report) != before
    assert main([*args, str(root)]) == 0
    assert len(json.loads(capsys.readouterr().out)["files"]) == 1

    assert main([*args, str(root / "*.md")]) == 0
    capsys.readouterr()
    report = json.loads(depfile.read_text())
    assert {"root": str(root), "pattern": "*.md"} in report["path_globs"]
    before = _stamp(report)
    (root / "three.md").write_text("Text.\n")
    assert _stamp(report) != before
    assert main([*args, str(first)]) == 0
    capsys.readouterr()
    report = json.loads(depfile.read_text())
    assert str(second) not in report["paths"]
    assert report["trees"] == report["path_globs"] == []


def test_depfile_plugin_dependencies(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        "from flowmark.lint_engine import LintRule, RuleFinding\n"
        "from flowmark.lint_dependencies import record_path\n"
        "def register_lint_rules(registry):\n"
        "    def check(context, options):\n"
        "        marker = record_path(context.source_path.parent / 'marker.txt')\n"
        "        if not marker.is_file():\n"
        "            return [RuleFinding('custom/marker', 'warning', 'Missing marker', 0, 1)]\n"
        "        return []\n"
        "    registry.register(LintRule('custom/marker', 'Marker', check=check))\n"
    )
    document = tmp_path / "doc.md"
    document.write_text("Text.\n")
    depfile = tmp_path / "deps.json"
    config = tmp_path / "settings.toml"
    config.write_text("[lint.rules]\n")
    args = [
        "--no-discover-plugins",
        "--config",
        str(config),
        "--plugin",
        str(plugin),
        "--format",
        "json",
        "--exit-zero",
        "--depfile",
        str(depfile),
        str(document),
    ]
    assert main(args) == 0
    assert any(d["rule"] == "custom/marker" for d in json.loads(capsys.readouterr().out)["files"][0]["diagnostics"])
    report = json.loads(depfile.read_text())
    marker = tmp_path / "marker.txt"
    assert {str(plugin), str(marker), str(config)} <= set(report["paths"])
    before = _stamp(report)
    marker.write_text("Present")
    assert _stamp(report) != before
    assert main(args) == 0
    assert not any(d["rule"] == "custom/marker" for d in json.loads(capsys.readouterr().out)["files"][0]["diagnostics"])
