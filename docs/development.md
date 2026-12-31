# Development

## Setting Up uv

This project is set up to use [uv](https://docs.astral.sh/uv/) to manage Python and dependencies.
First, be sure you [have uv installed](https://docs.astral.sh/uv/getting-started/installation/).

Then clone [dzackgarza/pandoc-flowmark](https://github.com/dzackgarza/pandoc-flowmark) and install the pinned reader with `just install-pandoc-flowmark`.

## CI lint authority

The development lint script delegates Ruff check and normalization to the same
canonical `ai-review-ci` Python recipes as the PR QC workflow. The CI build
checks out that infrastructure's `main` ref at the standard `~/ai-review-ci`
location and passes the actual event base SHA, so the global recipes select the
changed Python files and apply their authoritative rules. Without `--diff-base`,
local lint uses the authoritative whole-project selection. Codespell and
BasedPyright remain whole-project checks. `--check` does not rewrite source.

The CI build keeps the Linux/Python 3.14 matrix, full Git history for package
versioning, frozen dependency sync, 14-day package-resolution cool-off,
checksum-pinned Pandoc setup, and golden coverage and CLI tests. Dependency
advisory reporting remains nonblocking under the existing supply-chain backlog;
its isolated scanner remains pinned and does not alter the project's lockfile.

## Basic Developer Workflows

The `Makefile` simply offers shortcuts to `uv` commands for developer convenience.
(For clarity, GitHub Actions don’t use the Makefile and just call `uv` directly.)

```shell
# First, install all dependencies and set up your virtual environment.
# This simply runs `uv sync --all-extras` to install all packages,
# including dev dependencies and optional dependencies.
make install

# Regenerate README.md and format the docs, then run uv sync, lint, and test:
make

# Regenerate README.md from docs/shared/flowmark-readme-shared.md and format it:
make readme

# Build wheel:
make build

# Lint, typecheck, and test through the global QC tiers (ai-review-ci).
# The pre-commit and pre-push hooks run the first two; the push and CI tiers add
# the golden tests.
just test-commit
just test-push
just test-ci

# Run tests:
make test

# Run tryscript golden tests only:
make test-golden

# Run tryscript coverage/quality gates only:
make test-golden-coverage

# Delete all the build artifacts:
make clean

# Upgrade dependencies to compatible versions:
make upgrade

# To run tests by hand:
uv run pytest   # all tests
uv run pytest -s src/module/some_file.py  # one test, showing outputs
npx tryscript@0.1.7 run tests/tryscript/*.tryscript.md  # tryscript suite (pinned)
bash scripts/check-golden-coverage.sh  # quality/coverage checks

# Build and install current dev executables, to let you use your dev copies
# as local tools:
uv tool install --editable .

# Dependency management directly with uv:
# Add a new dependency:
uv add package_name
# Add a development dependency:
uv add --dev package_name
# Update to latest compatible versions (including dependencies on git repos):
uv sync --upgrade
# Update a specific package:
uv lock --upgrade-package package_name
# Update dependencies on a package:
uv add package_name@latest

# Run a shell within the Python environment:
uv venv
source .venv/bin/activate
```

See [uv docs](https://docs.astral.sh/uv/) for details.

## The Pandoc Reader

Flowmark parses Markdown only with `pandoc-flowmark`, a build of the Pandoc fork
[dzackgarza/pandoc](https://github.com/dzackgarza/pandoc), branch `flowmark-sourcepos`.
Formatting, linting, and verification all run it with the one reader format in
`src/flowmark/pandoc_reader.py` (`PANDOC_FORMAT`). The fork adds two Markdown reader
extensions:

- `sourcepos` wraps each block in a `Div` and each inline in a `Span` whose `data-pos`
  attribute is the node's source range (`line:column-line:column`, columns counted with
  tabs expanded to Pandoc's tab stop of 4). Superscript and subscript children retain authored ranges in the pinned reader.
  Other nodes re-parsed from a string, such as table cells, may lack individual ranges.
- `flowmark_tags` reads an unindented line holding one Jinja or Markdoc tag, comment,
  or variable, or one HTML comment, as its own block, so a list or table ends before it.

Each formatting pass in `src/flowmark/pandoc_source.py` reads the current text, edits
only at the ranges Pandoc reports, and hands the text to the next pass. Pandoc output
is cached by input text, so a pass that changes nothing costs the next one no Pandoc
run. `check_meaning_preserved` compares the Pandoc readings of the input and the result
and accepts only the named normalizations in `src/flowmark/pandoc_verify.py`.

Install the release build that CI pins:

```shell
just install-pandoc-flowmark
```

`FLOWMARK_PANDOC` names another executable, for example a local build of the fork.

Each Markdown reader invocation has a wall-clock deadline and a GHC heap limit
(`+RTS -M…M -RTS`, not a total process RSS limit). Both have a fixed part, 10 seconds
and 512 MiB, and a part in proportion to the length of the text: Pandoc reads ordinary
Markdown in linear time and memory, so a book needs more than a page, while a short
text that needs as much as a book is one of the pathological inputs below. A timeout
terminates and reaps the native reader. The reader stays in Flowmark's process group
so editor cancellation of that group also reaches Pandoc. Linting reports
`pandoc/parse-error` for resource exhaustion rather than returning a partial AST
or treating the document as clean; formatting refuses to write an unreadable
document. The dialect and source-position semantics are unchanged.

The underlying Markdown-parser pathology is already tracked upstream in
[Pandoc #1735](https://github.com/jgm/pandoc/issues/1735) and
[#11687](https://github.com/jgm/pandoc/issues/11687). A synthetic single paragraph
`"[a*b] " * 48` reproduces the bracket/emphasis interaction without the original
SageMath document. Use the real reader with a deadline when investigating it.

## Linting a Long Document

A lint takes time in proportion to the length of the text. A rule therefore does not
search the text for each node, count lines from its start for each finding, or compare
each finding with each region. These are there for it:

- `placed_nodes` (`lint_rules.py`) gives the nodes of the lint reading with their source
  ranges, so a search for a delimiter stays inside the node.
- `LineIndex`, `SpanIndex` and `BoundaryIndex` (`source_index.py`) answer which line an
  offset is on, whether a region holds it, and which delimiters surround it, by a
  search in a sorted list. rust-analyzer's `LineIndex` is the model.
- The macro rules find the macros that can occur in a formula by its trigrams, as Google
  Code Search finds the files that can match a regular expression.

## The Language Server

`src/flowmark/language_server.py` holds the protocol side of `flowmark-server`, on
[pygls](https://pygls.readthedocs.io/), and `src/flowmark/server_jobs.py` the work on one
document, which runs in worker processes that stay alive. The checks are Python code
that would hold up every other message of a single process, so the work is in processes,
as in Black's `blackd`. Ruff's server uses threads for it, which Rust allows.

[Pebble](https://pebble.readthedocs.io/) provides the process pool, because it can end
one running job and replace its worker. The pool of the standard library cannot.
A worker leads its own process group, so the end of a job reaches its Pandoc process.

Each reading still starts one Pandoc process. `pandoc server` would keep one process for
all readings, but it has no request to stop a conversion, only a time limit for all of
them, and its heap limit would count for all conversions together: one document that
exhausts it would end the readings of the others. A worker keeps its last readings
instead (`reading_cache.py`, limited by the length of the texts), so a text whose context alone changed
needs no Pandoc process at all.

## The Note Corpus

`tests/notes` holds excerpts of real notes on which flowmark reported a false
positive, missed a defect, or changed a document's meaning.
Each excerpt is copied verbatim from the note, with only the lines needed to
reproduce the behavior, and it fails on the flowmark build that had the problem.
`tests/test_note_corpus.py` pins every warning and error on each excerpt, checks that
formatting keeps its meaning, and checks each machine-applicable fix.

A defect found in a note is a report against flowmark.
Add the excerpt here and change flowmark; never repair the note by hand, because that
deletes the only copy of the real case.

## Agent Rules

See [.cursor/rules](.cursor/rules) for agent rules.
These are written for [Cursor](https://www.cursor.com/) but are also used by other agents because the Makefile will generate `CLAUDE.md` and `AGENTS.md` from the same rules.

```shell
make agent-rules
```

## IDE setup

If you use VSCode or a fork like Cursor or Windsurf, you can install the following extensions:

- [Python](https://marketplace.visualstudio.com/items?itemName=ms-python.python)

- [Based Pyright](https://marketplace.visualstudio.com/items?itemName=detachhead.basedpyright) for type checking.
  Note that this extension works with non-Microsoft VSCode forks like Cursor.

## Publishing Releases

See [publishing.md](publishing.md) for instructions on publishing to PyPI.

## Documentation

- [uv docs](https://docs.astral.sh/uv/)

- [basedpyright docs](https://docs.basedpyright.com/latest/)

* * *

*This file was built with [simple-modern-uv](https://github.com/jlevy/simple-modern-uv).*
