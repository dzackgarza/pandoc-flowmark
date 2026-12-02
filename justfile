ai_review_ci_schema_version := "1"
ai_review_ci_profile := "python"
ai_review_ci_ref := "main"
ai_review_ci_release_channel := "main"
ai_review_ci_workflow_template_version := "1"
ai_review_ci_local_delegation := "global-justfile"
ai_review_ci_default_branch := "main"

[doc("List available recipes.")]
[private]
default:
    @just --list

[doc("Run the commit-tier QC gate through global ai-review-ci (invoked by pre-commit).")]
[private]
test-commit:
    @just -f ~/ai-review-ci/justfiles/python.just -d . test-commit

[doc("Run the push-tier QC gate: global suite plus flowmark's golden CLI tests.")]
[private]
test-push:
    @just -f ~/ai-review-ci/justfiles/python.just -d . test-push
    @make test-golden

[doc("Run the CI acceptance gate: global CI QC plus flowmark's golden CLI tests.")]
[private]
test-ci:
    @just -f ~/ai-review-ci/justfiles/python.just -d . test-ci
    @make test-golden

[doc("Run the full local suite (pytest + golden tryscript tests) for the dev inner loop.")]
[private]
test:
    @make test

[doc("Run only the Python unit tests (fast inner loop).")]
[private]
test-unit:
    uv run pytest

[doc("Run the golden CLI tests.")]
[private]
test-golden:
    @make test-golden

[doc("Auto-format docs/markdown with flowmark.")]
[private]
format:
    @make format

[doc("Build the distribution.")]
[private]
build:
    @make build

[doc("Install the pinned pandoc-flowmark reader into `bindir`.")]
[private]
install-pandoc-flowmark bindir=(home_directory() / ".local/bin"):
    #!/usr/bin/env bash
    set -euo pipefail
    tag=flowmark-3.10.2-8
    dir="$(mktemp -d)"
    curl -sSfL -o "$dir/pandoc-flowmark.tar.gz" "https://github.com/dzackgarza/pandoc/releases/download/$tag/$tag-linux-amd64.tar.gz"
    echo "32994040e7f7f9d419afa213781ae4e8373ef778ec438f1c0dfb9b745073899a  $dir/pandoc-flowmark.tar.gz" | sha256sum -c -
    tar xzf "$dir/pandoc-flowmark.tar.gz" -C "$dir"
    mkdir -p "{{bindir}}"
    install -m755 "$dir/$tag-linux-amd64/pandoc-flowmark" "{{bindir}}/pandoc-flowmark"
    pandoc-flowmark --version | head -1

[doc("Run the scheduled whole-tree audit (semgrep and debt scans) through the central implementation.")]
[private]
ambient:
    @just -f ~/ai-review-ci/justfiles/python.just -d . ambient

[doc("Run one test file or an exact case in that file.")]
test-file file case="":
    @ai-test-focus --runner pytest --file {{quote(file)}} {{if case == "" { "" } else { "--case " + quote(case) }}}
