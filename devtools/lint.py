"""Run project spelling and typing checks and delegate Ruff to central QC.

Check mode reports drift without rewriting the checkout. The global QC recipes
own Ruff configuration, file selection and check/fix behavior.
"""

import argparse
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

from funlog import log_calls
from rich import get_console, reconfigure
from rich import print as rprint

SRC_PATHS = ["src", "tests", "devtools"]
DOC_PATHS = ["README.md"]


reconfigure(emoji=not get_console().options.legacy_windows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--diff-base", help="Check the exact committed diff against this base; otherwise lint the whole project.")
    args = parser.parse_args()
    check = args.check
    qc_env = dict(os.environ)
    if args.diff_base is None:
        qc_env["QC_TIER"] = "ambient"
    else:
        subprocess.run(["git", "cat-file", "-e", f"{args.diff_base}^{{commit}}"], check=True)
        qc_env["QC_TIER"] = "test-ci"
        qc_env["DIFF_COVER_BASE"] = args.diff_base
    rprint()
    rprint(f"[bold cyan]Mode: {'check' if check else 'fix'}[/bold cyan]")

    errcount = 0
    errcount += run(["codespell", *([] if check else ["--write-changes"]), *SRC_PATHS, *DOC_PATHS], os.environ)
    qc = ["just", "-f", str(Path.home() / "ai-review-ci" / "justfiles" / "python.just"), "-d", "."]
    if check:
        errcount += run([*qc, "_ci-ruff-check"], qc_env)
        errcount += run([*qc, "_ci-ruff-format"], qc_env)
    else:
        errcount += run([*qc, "_normalize"], qc_env)
    errcount += run(["basedpyright", "--stats", *SRC_PATHS], os.environ)

    rprint()

    if errcount != 0:
        rprint(f"[bold red]:x: Lint failed with {errcount} errors.[/bold red]")
        if not check:
            rprint("[bold yellow]Inspect the failed canonical lint checks before committing.[/bold yellow]")
    else:
        rprint("[bold green]:white_check_mark: Lint passed![/bold green]")
    rprint()

    return errcount


@log_calls(level="warning", show_timing_only=True)
def run(cmd: list[str], env: Mapping[str, str]) -> int:
    rprint()
    rprint(f"[bold green]>> {' '.join(cmd)}[/bold green]")
    errcount = 0
    try:
        subprocess.run(cmd, text=True, check=True, env=env)
    except KeyboardInterrupt:
        rprint("[yellow]Keyboard interrupt - Cancelled[/yellow]")
        errcount = 1
    except subprocess.CalledProcessError as e:
        rprint(f"[bold red]Error: {e}[/bold red]")
        errcount = 1

    return errcount


if __name__ == "__main__":
    exit(main())
