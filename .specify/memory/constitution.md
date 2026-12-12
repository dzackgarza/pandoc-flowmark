# pandoc-flowmark constitution

The existing repository governing sources are [AGENTS.md](../../AGENTS.md), [CONTRIBUTING.md](../../CONTRIBUTING.md), [README.md](../../README.md). Preserve their requirements and acceptance criteria.

Every authorized work unit follows the [shared native Spec Kit workflow](https://github.com/dzackgarza/ai/blob/main/spec-kit/workflows/README.md). The global policy supplies the common constitution defaults and required contribution alignment; the existing repository-specific rules govern the substantive work. The owning issue and its existing feature artifacts retain requirements, dependencies, proofs, tests and delivery evidence. No local copy of the global workflow or Frontier extension is required.

## Sources

| ID | Source | What it governs |
| --- | --- | --- |
| AG | [AGENTS.md](../../AGENTS.md) | Planning through itree and Spec Kit, development and supply-chain entry points, agent memory, the review failure model and evidence standard |
| RD | [docs/shared/flowmark-readme-shared.md](../../docs/shared/flowmark-readme-shared.md), generated into [README.md](../../README.md) | Product contract: one Pandoc reader, range-only edits, the write gate, the supported Pandoc extensions, conservative defaults, dependencies |
| ARCH | [ARCHITECTURE.md](../../ARCHITECTURE.md) and [docs/architecture/](../../docs/architecture/) | Source-derived subsystem map at `3543acc` |
| VER | [src/flowmark/pandoc_verify.py](../../src/flowmark/pandoc_verify.py) | The meaning-comparison gate and its declared `NORMALIZATIONS` |
| DEV | [docs/development.md](../../docs/development.md), [Makefile](../../Makefile), [justfile](../../justfile), [.github/workflows/ci.yml](../../.github/workflows/ci.yml) | Development workflows, QC tiers, CI steps |
| SCS | [SUPPLY-CHAIN-SECURITY.md](../../SUPPLY-CHAIN-SECURITY.md) | Dependency cool-off, lockfile, install and audit rules |
| TODO | [TODO.md](../../TODO.md) | Division of work between the linter and review |
| CON | [CONTRIBUTING.md](../../CONTRIBUTING.md) | Contribution policy format |
| HIST | [docs/project/specs/done/](../../docs/project/specs/done/) | Historic plans and validations from the inherited Speculate workflow; records, not current requirements |
| #21, #23, #46, #54, #75 | Open issues | Ledger and backlog grouping; QC debt; display-layout churn; one source coordinate model |

## Core Principles

### F1. Pandoc reads the document, and only Pandoc

Every Markdown document is read by one reader: the `pandoc-flowmark` executable built from the `flowmark-sourcepos` branch of [dzackgarza/pandoc](https://github.com/dzackgarza/pandoc), or the executable named by `FLOWMARK_PANDOC` (RD; `pandoc_reader.pandoc_executable`). No second Markdown parser is added and no part of Pandoc's grammar is re-derived in Python (VER module docstring; #75 states this as a constraint). A missing reader is an error, never a silent fallback (VER). Formatting, linting, verification and bibliography handling all resolve the reader through `pandoc_executable()`.

### F2. Edit only the ranges the reader reports

Every formatting step edits source only at the ranges that the reader's `sourcepos` extension reports, so text the formatter does not change keeps its exact bytes, including raw TeX, attributes and template tags (RD). Derived source facts (character coordinates, tab and CR handling, regions) come from one coordinate model; #75 owns removing the parallel reconstructions that exist today.

### F3. Refuse a write whose meaning changed

Before writing, the original and the result are parsed with the same reader and compared (VER). The only accepted differences are inline whitespace spelling (Space versus SoftBreak, whitespace beside an ellipsis created by `typography/ellipses.py`) and the declared normalizations in `NORMALIZATIONS`: unbolding a heading, list tightness, smart quotes, alert type case, lazy-list continuation, and hyphen-join. Every other AST difference is a defect and raises. Adding a deliberate normalization means adding it to `NORMALIZATIONS` with a reporting text and tests in `tests/test_pandoc_verify.py`; widening the whitespace canonicalization to absorb a defect is not allowed.

### F4. Hand-made display layout is malformed input, not a formatter case

Source that Pandoc reads differently from what its author meant (a fence opener read as paragraph text, punctuation typed inside display math at the closer, hand-numbered proof steps) is reported as malformed input, and the source is corrected. The formatter does not gain rules that preserve such layouts against Pandoc's reading (#54, #48 closed as not a flowmark defect, the PR #49 / #50 revert). Semantic structure that Pandoc supports is kept.

### F5. Conservative, configurable defaults

Formatting is conservative enough to run automatically on save or after any pipeline stage; defaults are opinionated but adjustable, with built-in < auto < configuration file < explicit flag precedence (RD, ARCH `format_cli`). The runtime dependency set stays small: the reader executable, `pathspec`, `platformdirs`, `rapidfuzz`, `strif` (RD).

### F6. The linter checks syntax and recoverable local structure; review checks mathematics

Rules that are mechanically checkable (house delimiter macros, semantic macro arity, TikZCD source syntax, display-math economy) are hard linter rules; bare cardinality syntax, statement-block structure, untyped vague-zero phrases and adjectival map prose are warning-level rules; mathematical type correctness and epistemic status are left to annotations and review, not heuristic lint (TODO).

### F7. README is generated

`README.md` is generated from `docs/shared/flowmark-readme-shared.md` by `make readme`; edits go to the shared source and the README is regenerated (RD header, Makefile `readme`).

### F8. Supply chain

No dependency is added or upgraded to a version less than 14 days old, across the whole resolved set, runtime and dev groups alike; `uv.lock` is committed, CI installs frozen, runners and tools are pinned (uv version, just action SHA, `tryscript@0.1.7`, the `pandoc-flowmark` release tag and its SHA-256 in `install-pandoc-flowmark`), and the dependency audit runs isolated with a pinned scanner (SCS, DEV).

### F9. Completion is judged against the original contract

A completion claim is judged against the owning issue's original requirement, with its quantifiers intact; summaries, PR text, passing checks and resolved threads are not evidence; tests count only when they exercise the real production path (AG Review Guidelines). A passing `just test-ci` does not show QC debt cleared, because the central runner records those families as nonblocking (#46 correction).

### F10. Contribution policies

A recorded class of mistake gets a policy with a category, a stable identifier, a bad contribution and its replacement (CON). None is recorded yet.

## Engineering defaults particular to this repository

### E1. Test tiers

- Unit and integration: `uv run pytest` over `src` and `tests` (pyproject `testpaths`); tests that read documents need the reader executable on `PATH`.
- Golden CLI tests: 13 tryscript files in `tests/tryscript/`, run with `npx tryscript@0.1.7`, with structural gates in `scripts/check-golden-coverage.sh`.
- Reference documents: `tests/testdocs/testdoc.expected.*.md`, reset only by `make reset-ref-docs` after the actual output has been checked.

### E2. Feedback loop

The development feedback loop, its recipes and its timing are specified in [specs/000-feedback-loop/spec.md](../../specs/000-feedback-loop/spec.md).

## Governance

This constitution restates the repository's governing sources; where it and a cited source disagree, the source is corrected or this file is amended, and the disagreement is not left standing. The global Spec Kit workflow and its constitution defaults apply unchanged. Amendments follow semantic versioning: a principle removed or redefined is a major change, a principle added a minor change, a clarification a patch.

**Version**: 1.0.0 | **Ratified**: 2026-12-12 | **Last Amended**: 2026-12-12
