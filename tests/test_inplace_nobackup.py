from contextlib import AbstractContextManager
from pathlib import Path

import pytest
import strif

import flowmark.reformat_api
from flowmark.cli import main


def test_nobackup_passes_strif_its_no_backup_value(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str | None] = []

    def recording_atomic_output_file(path: Path | str, **kwargs: str | bool | None) -> AbstractContextManager[Path]:
        calls.append(kwargs.get("backup_suffix"))
        return strif.atomic_output_file(path, **kwargs)

    monkeypatch.setattr(flowmark.reformat_api, "atomic_output_file", recording_atomic_output_file)
    document = tmp_path / "doc.md"
    document.write_text("# Title\n\n-   item\n")
    monkeypatch.chdir(tmp_path)

    assert main(["--inplace", "--nobackup", "doc.md"]) == 0

    assert calls == [None]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["doc.md"]
