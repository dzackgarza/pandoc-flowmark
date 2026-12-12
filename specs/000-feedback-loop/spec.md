# Feature Specification: Development feedback loop

**Feature Branch**: `000-feedback-loop`
**Created**: 2026-12-12
**Status**: Draft (records the measured current state; unmet requirements are marked)
**Input**: Global Spec Kit constitution defaults (feedback-loop spec, test tiers,
feedback cadence, timing history) applied to this repository's `justfile`,
`Makefile` and CI workflow.

This is the one specification of how a change to pandoc-flowmark is exercised
while it is being made, and the only one that states timing.

## Current state (measured at ee1e070)

| Recipe | Visibility | What it runs |
| --- | --- | --- |
| `test-file file case=""` | public | `ai-test-focus --runner pytest --file <file> [--case <case>]` |
| `test-unit` | private | `uv run pytest`: every module under `src` and `tests` |
| `test-golden` | private | `make test-golden`: `npx tryscript@0.1.7 run tests/tryscript/*.tryscript.md` (13 files) |
| `test` | private | `make test`: `uv run pytest`, then the golden suite |
| `test-commit` | private | central `python.just test-commit`: syntax checks of staged files |
| `test-push` | private | central `python.just test-push` (syntax checks of outgoing files), then `make test-golden` |
| `test-ci` | private | central `python.just test-ci`, then `make test-golden` |
| `install-pandoc-flowmark bindir` | private | downloads release `flowmark-3.10.2-8` of dzackgarza/pandoc, checks its SHA-256, installs `pandoc-flowmark` |

CI (`.github/workflows/ci.yml`) does not call these recipes: on Ubuntu with
Python 3.14 and `UV_EXCLUDE_NEWER="14 days"` it runs a frozen `uv sync`,
`devtools/lint.py --check --diff-base <base>`, `just install-pandoc-flowmark`,
`uv run pytest`, a nonblocking pinned `pip-audit`,
`scripts/check-golden-coverage.sh`, and the golden suite.

Every test that formats or lints a document runs the reader executable
(`pandoc-flowmark`, or `FLOWMARK_PANDOC`); `pandoc_reader.pandoc_executable()`
raises when it is missing.

## User Scenarios & Testing

### User Story 1 - Exercise one behavior while editing (Priority: P1)

A contributor changing one formatter or lint rule runs the module that covers
it and gets a pass/fail answer with a log.

**Independent Test**: `just test-file tests/test_pandoc_verify.py` runs the
meaning-gate module alone.

**Acceptance Scenarios**:

1. **Given** a synced environment and the reader on `PATH`, **When** the
   contributor runs `just test-file <module> [case]`, **Then** only that
   module or case runs and the result and log location are reported.
2. **Given** the reader is missing, **When** a test needs it, **Then** the
   run fails with the reader error, not a skipped or degraded comparison.

### User Story 2 - Hooks gate only what is leaving (Priority: P1)

**Independent Test**: stage a Python file with a syntax error and run
`just test-commit`; the commit tier rejects it naming the file.

### User Story 3 - Golden CLI behavior is checked before merge (Priority: P2)

**Independent Test**: `make test-golden` runs the 13 tryscript files against
the installed `flowmark` and `flowmark-lint` commands.

## Requirements

- **FR-001**: A public focused recipe MUST run one module or case through the
  shared focused runner. *Current state: met (`test-file`).*
- **FR-002**: Focused runs MUST stay within the shared focused bound and keep
  their logs where the shared runner keeps them. *Current state: met by
  delegation to `ai-test-focus`.*
- **FR-003**: `test-commit` and `test-push` MUST check only staged and
  outgoing files and MUST NOT install, build or run a suite. *Current state:
  not met. `test-commit` meets it; `test-push` also runs the whole golden
  suite through `npx`, which may fetch `tryscript` and runs every tryscript
  file against the reader. The golden suite belongs to `test-ci`, which
  already runs it, and to CI.*
- **FR-004**: The golden suite MUST run in CI on every push to the default
  branch, with `scripts/check-golden-coverage.sh` before it. *Current state:
  met (`ci.yml`).*
- **FR-005**: The reader MUST be the pinned release with a verified checksum
  in CI and in `install-pandoc-flowmark`. *Current state: met.*
- **FR-006**: Every tool a test recipe downloads MUST be pinned
  (constitution F8). *Current state: met (`tryscript@0.1.7`, the reader tag
  and digest, the `pip-audit` version, the uv version and the `setup-just`
  commit).*
- **FR-007**: Timing history of focused runs and hooks MUST be kept where the
  global default says it ships with the repository. *Current state: not met;
  the shared runner keeps logs and hook timing under the Git common directory,
  out of Git. The conflict between the global default and the central
  implementation is
  [dzackgarza/ai#84](https://github.com/dzackgarza/ai/issues/84).*

## Success Criteria

- **SC-001**: Any one test module or case runs with a single public command.
- **SC-002**: No hook runs a suite or an install (not met while FR-003 is
  not met).
- **SC-003**: The golden suite and its coverage gate run on every CI build.

## Assumptions

- The reader is installed once per machine with `just install-pandoc-flowmark`;
  that install is not part of any focused run or hook.
- `make test` and `make` (format, install, lint, test) are on-demand
  workflows, not feedback-loop steps.
