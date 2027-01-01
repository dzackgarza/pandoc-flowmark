"""Mathematical-authoring lint rules, driven through lint_text and the CLI."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import pytest

from flowmark.lint import LintOptions, fix_text, lint_text
from flowmark.lint_cli import main


def options(context: Mapping[str, object]) -> LintOptions:
    return LintOptions(
        context=context,
        discover_plugins=False,
    )


def tex_context(values: dict[str, object]) -> dict[str, object]:
    return {"tex": values}


def compiler_context(diagnostics: list[dict[str, object]]) -> dict[str, object]:
    return {"compiler": {"tikz": {"diagnostics": diagnostics}}}


def test_tex_macro_sources_drive_unknown_and_candidate_rules(tmp_path: Path) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "defs.tex").write_text("\\newcommand{\\RR}{\\mathbb{R}}\n\\newcommand{\\CompilerOnly}[1]{#1}\n")
    source = "TODO: revise.\n\nUse $\\epsilon_x + \\epsilon_y + \\varepsilon_z$, $\\RR + \\CompilerOnly{x} + \\mathbb{R}$, and $\\DefinitelyMissing$.\n"
    diagnostics = lint_text(
        source,
        options(
            tex_context(
                {
                    "macro_sources": [str(macros)],
                    "packages": ["amssymb"],
                }
            )
        ),
    )
    rules = {diagnostic.rule for diagnostic in diagnostics}
    assert "tex/unknown-command" in rules
    assert "math/notation-consistency" in rules
    assert "math/user-macro-candidates" in rules
    assert "document/authorial-residue" in rules
    unknown = [diagnostic for diagnostic in diagnostics if diagnostic.rule == "tex/unknown-command"]
    assert len(unknown) == 1
    assert unknown[0].data == {"command": "\\DefinitelyMissing", "kind": "unknown"}
    prefer = next(diagnostic for diagnostic in diagnostics if diagnostic.rule == "math/user-macro-candidates")
    assert prefer.data == {"candidates": ("\\RR",)}
    assert next(d for d in diagnostics if d.rule == "math/notation-consistency").severity.value == "info"
    assert prefer.severity.value == "hint"


def test_packages_of_pandocs_latex_template_are_loaded() -> None:
    """Pandoc's default LaTeX template loads `amsmath`, `amssymb` and `xcolor`."""
    source = "Use $\\operatorname{O}(L) \\cong \\mathbb{Z}$, $\\text{a} \\colon x$, and $\\color{red} y$.\n"
    assert not any(diagnostic.rule == "tex/unknown-command" for diagnostic in lint_text(source))


def test_json_macro_source_supplies_names_and_expansions(tmp_path: Path) -> None:
    macros = tmp_path / "macros.json"
    macros.write_text(
        json.dumps(
            {
                "RR": "\\mathbb{R}",
                "pair": ["\\left( #1, #2 \\right)", 2],
            }
        )
    )
    source = "Use $\\RR + \\pair{x}{y} + \\mathbb{R}$.\n"
    diagnostics = lint_text(
        source,
        options(tex_context({"macro_sources": [str(macros)], "packages": ["amssymb"]})),
    )
    assert not any(diagnostic.rule == "tex/unknown-command" for diagnostic in diagnostics)
    assert any(diagnostic.rule == "math/user-macro-candidates" and diagnostic.data == {"candidates": ("\\RR",)} for diagnostic in diagnostics)


def test_house_delimiter_rule_uses_only_semantic_delimiter_macros(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros.tex"
    macros.write_text(
        "\\DeclarePairedDelimiter{\\qty}{(}{)}\n"
        "\\newcommand{\\functionfield}[1]{(#1)}\n"
        "\\newcommand{\\abs}[1]{\\left\\lvert #1 \\right\\rvert}\n"
        "\\newcommand{\\cardinality}[1]{\\left\\lvert #1 \\right\\rvert}\n"
        "\\newcommand{\\norm}[1]{\\left\\lVert #1 \\right\\rVert}\n"
    )
    source = "$\\left( x \\right) + \\bigl( y \\bigr) + \\left\\lvert G \\right\\rvert + \\left\\lVert v \\right\\rVert$.\n"
    diagnostics = [item for item in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if item.rule == "math/house-delimiter-macro"]
    assert len(diagnostics) == 4
    replacements = [item.suggestions[0].replacement for item in diagnostics]
    assert replacements == ["\\qty{x}", "\\qty{y}", "\\abs{G}", "\\norm{v}"]
    assert all(item.fix == item.suggestions[0] for item in diagnostics)
    assert all("functionfield" not in item.message for item in diagnostics)
    assert all("cardinality" not in item.message for item in diagnostics)


def test_semantic_macro_arity_requires_braced_required_arguments(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros.tex"
    macros.write_text("\\newcommand{\\disc}[1]{\\operatorname{disc}(#1)}\n\\newcommand{\\padiccompletion}[2]{#1_{#2}}\n\\newcommand{\\optional}[2][d]{#2}\n")
    source = "$\\disc L + \\disc(L) + \\disc{L} + \\padiccompletion R p + \\padiccompletion{R}{p} + \\optional{x} + \\optional[q]{x}$.\n"
    diagnostics = [item for item in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if item.rule == "tex/macro-arity"]
    assert len(diagnostics) == 3
    assert [item.severity.value for item in diagnostics] == ["error", "error", "error"]
    assert [item.suggestions[0].replacement for item in diagnostics] == [
        "\\disc{L}",
        "\\disc{L}",
        "\\padiccompletion{R}{p}",
    ]


def test_manual_cardinality_is_limited_to_named_objects(tmp_path: Path) -> None:
    macros = tmp_path / "macros.tex"
    macros.write_text("\\newcommand{\\cardinality}[1]{\\left\\lvert #1 \\right\\rvert}\n\\newcommand{\\abs}[1]{\\left\\lvert #1 \\right\\rvert}\n")
    source = "$|G| + \\lvert A_M\\rvert + |x| + \\abs{G}$.\n"
    diagnostics = [item for item in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if item.rule == "math/manual-cardinality"]
    assert [item.suggestions[0].replacement for item in diagnostics] == [
        "\\cardinality{G}",
        "\\cardinality{A_M}",
    ]
    assert all(item.fix is None for item in diagnostics)


def test_manual_notation_lists_every_matching_parameterized_macro(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "angles.tex").write_text(
        "\\newcommand{\\la}{\\langle}\n"
        "\\newcommand{\\ra}{\\rangle}\n"
        "\\newcommand{\\gens}[1]{\\left\\langle{#1}\\right\\rangle}\n"
        "\\newcommand{\\bracket}[1]{\\left\\langle #1 \\right\\rangle}\n"
        "\\newcommand{\\ip}[2]{{\\left\\langle {#1},~{#2} \\right\\rangle}}\n"
    )
    source = "Use $\\langle x,y\\rangle$.\n"
    diagnostics = [
        diagnostic
        for diagnostic in lint_text(
            source,
            options(tex_context({"macro_sources": [str(macros)]})),
        )
        if diagnostic.rule == "math/user-macro-candidates"
    ]
    assert len(diagnostics) == 1
    assert set(cast(list[str], diagnostics[0].data["candidates"])) == {
        "\\bracket{…}",
        "\\gens{…}",
        "\\ip{…}{…}",
    }


@pytest.mark.parametrize(
    ("manual", "replacement"),
    (
        (r"sign(L)", r"\signature{L}"),
        (r"sn(g)", r"\spinornorm{g}"),
        (r"C_{n}", r"\cyclicgroup{n}"),
        (r"\bigperp", r"\orthogonalsum"),
        (
            r"Eq(f,g) \longrightarrow X "
            r"\mathrel{\underset{g}{\overset{f}{\rightrightarrows}}} Y",
            r"\equalizer{X}{Y}{f}{g}",
        ),
        (
            r"X \mathrel{\underset{g}{\overset{f}{\rightrightarrows}}} Y "
            r"\longrightarrow Coeq(f,g)",
            r"\coequalizer{X}{Y}{f}{g}",
        ),
        (r"T^{\perp_L}", r"\perpin{L}{T}"),
        (r"\Orth^{\mathrm{discker}}(L)", r"\discriminantkernel{L}"),
        (r"\Orth^{\mathrm{disccoker}}(A_L)", r"\discriminantcokernel{A_L}"),
        (r"\Orth^{\mathrm{snker}}(L)", r"\spinorkernel{L}"),
        (r"\Orth^{\mathrm{sncoker}}(L)", r"\spinorcokernel{L}"),
        (
            r"\Orth^{\mathrm{discker},\mathrm{snker}}(L)",
            r"\discriminantspinorkernel{L}",
        ),
        (r"W(L)", r"\orthogonalreflectiongroup{L}"),
        (r"Mon(L)", r"\monodromygroup{L}"),
        (r"E(L)", r"\eichlergroup{L}"),
        (r"MM(L)", r"\mirandamorrisongroup{L}"),
        (r"I(L)", r"\nikulinobstructiongroup{L}"),
        (r"g(L)", r"\genusgroup{L}"),
    ),
)
def test_semantic_macro_rule_catches_common_manual_notation(tmp_path: Path, manual: str, replacement: str) -> None:
    macros = tmp_path / "semantic.tex"
    names = (
        "signature",
        "spinornorm",
        "cyclicgroup",
        "orthogonalsum",
        "equalizer",
        "coequalizer",
        "perpin",
        "discriminantkernel",
        "discriminantcokernel",
        "spinorkernel",
        "spinorcokernel",
        "discriminantspinorkernel",
        "orthogonalreflectiongroup",
        "monodromygroup",
        "eichlergroup",
        "mirandamorrisongroup",
        "nikulinobstructiongroup",
        "genusgroup",
    )
    macros.write_text("".join(f"\\newcommand{{\\{name}}}{{x}}\n" for name in names))
    diagnostics = [
        diagnostic
        for diagnostic in lint_text(
            f"Use ${manual}$.\n",
            options(tex_context({"macro_sources": [str(macros)]})),
        )
        if diagnostic.rule == "math/manual-semantic-macro"
    ]
    assert len(diagnostics) == 1
    assert diagnostics[0].suggestions[0].replacement == replacement


def test_semantic_macro_rule_accepts_canonical_calls(tmp_path: Path) -> None:
    macros = tmp_path / "semantic.tex"
    macros.write_text("\\newcommand{\\signature}[1]{x}\n\\newcommand{\\perpin}[2]{x}\n\\newcommand{\\discriminantkernel}[1]{x}\n")
    source = r"Use $\signature{L}$, $\perpin{L}{T}$, and $\discriminantkernel{L}$."
    assert not [diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/manual-semantic-macro"]


def test_parameterized_macro_candidates_respect_required_structure(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "angles.tex").write_text("\\newcommand{\\gens}[1]{\\left\\langle{#1}\\right\\rangle}\n\\newcommand{\\ip}[2]{{\\left\\langle {#1},~{#2} \\right\\rangle}}\n")
    source = "Use $\\langle x\\rangle$.\n"
    diagnostic = next(
        diagnostic
        for diagnostic in lint_text(
            source,
            options(tex_context({"macro_sources": [str(macros)]})),
        )
        if diagnostic.rule == "math/user-macro-candidates"
    )
    assert diagnostic.data == {"candidates": ("\\gens{…}",)}


def test_macro_candidate_requires_complete_tex_control_words(tmp_path: Path) -> None:
    macros = tmp_path / "macros.tex"
    macros.write_text("\\newcommand{\\bd}{{\\del}}\n")
    source = "The value is $\\delta$, while the operator is $\\del$.\n"

    diagnostics = [
        diagnostic
        for diagnostic in lint_text(
            source,
            options(tex_context({"macro_sources": [str(macros)]})),
        )
        if diagnostic.rule == "math/user-macro-candidates"
    ]

    assert [(diagnostic.column, diagnostic.data) for diagnostic in diagnostics] == [(47, {"candidates": ("\\bd",)})]


def test_trailing_argument_macro_candidate_matches_manual_expansion(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "compact.tex").write_text("\\newcommand{\\compactification}[1]{\\overline{#1}}\n")
    source = "The compactification is $\\overline{\\mathcal{M}}$ here.\n"

    diagnostics = [diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/user-macro-candidates"]

    assert len(diagnostics) == 1
    assert diagnostics[0].data == {"candidates": ("\\compactification{…}",)}
    assert diagnostics[0].suggestions[0].replacement == "\\compactification{\\mathcal{M}}"


def test_trailing_argument_macro_candidate_reads_unbraced_argument(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "compact.tex").write_text("\\newcommand{\\closed}[1]{\\overline{#1}}\n")
    source = "Compare $\\overline x$ with $\\overline{y}$.\n"

    diagnostics = [diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/user-macro-candidates"]

    assert [(diagnostic.column, diagnostic.suggestions[0].replacement) for diagnostic in diagnostics] == [
        (10, "\\closed{x}"),
        (29, "\\closed{y}"),
    ]


def test_trailing_argument_macro_candidate_ignores_partial_control_words(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "compact.tex").write_text("\\newcommand{\\closed}[1]{\\overline{#1}}\n")
    source = "The command $\\overlined$ is not a macro here.\n"

    assert not [diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/user-macro-candidates"]


def test_trailing_argument_macro_candidate_requires_an_argument(tmp_path: Path) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "compact.tex").write_text("\\newcommand{\\closed}[1]{\\overline{#1}}\n")
    source = "A bare $\\overline$ stands alone.\n"

    assert not [diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/user-macro-candidates"]


def test_macro_candidate_span_reclaims_braces_normalization_dropped(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "defs.tex").write_text("\\newcommand{\\Agn}{\\mathrm{A}}\n\\newcommand{\\Agbar}{\\overline{\\Agn}}\n")
    source = "The fibre is $\\overline{\\Agn}$ here.\n"

    diagnostic = next(diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/user-macro-candidates")

    assert diagnostic.message == ("`\\overline{\\Agn}` matches a macro; consider `\\Agbar` instead.")
    assert source[diagnostic.column - 1 : diagnostic.end_column - 1] == "\\overline{\\Agn}"


def test_macro_candidates_of_one_notation_are_a_choice_of_meaning(
    tmp_path: Path,
) -> None:
    """Two macros with one body are two meanings that share notation."""
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "defs.tex").write_text("\\newcommand{\\discriminant}{\\Delta}\n\\newcommand{\\laplacian}{\\Delta}\n")
    source = "The operator is $\\Delta$ here.\n"

    diagnostic = next(diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/user-macro-candidates")

    assert diagnostic.message == ("`\\Delta` is the notation of 2 macros with different meanings; use the macro of the meaning here: `\\discriminant` or `\\laplacian`.")
    assert [suggestion.replacement for suggestion in diagnostic.suggestions] == [
        "\\discriminant",
        "\\laplacian",
    ]
    assert diagnostic.fix is None


def alias_context(tmp_path: Path, aliases: dict[str, object]) -> LintOptions:
    macros = tmp_path / "macros"
    macros.mkdir(parents=True)
    (macros / "defs.tex").write_text(
        "\\newcommand{\\divisorof}[1]{\\operatorname{div}(#1)}\n"
        "\\newcommand{\\divisibility}[1]{\\operatorname{div}(#1)}\n"
        "\\newcommand{\\characteristic}{\\operatorname{char}}\n"
    )
    shortcuts = tmp_path / "shortcuts.json"
    shortcuts.write_text(json.dumps(aliases))
    return options(tex_context({"macro_sources": [str(macros)], "macro_aliases": [str(shortcuts)]}))


def test_retired_alias_of_one_macro_is_fixed_to_its_canonical_name(
    tmp_path: Path,
) -> None:
    source = "The field has $\\chr k = p$.\n"

    diagnostic = next(diagnostic for diagnostic in lint_text(source, alias_context(tmp_path, {"chr": "characteristic"})) if diagnostic.rule == "tex/unknown-command")

    assert diagnostic.message == ("`\\chr` is a retired alias of `\\characteristic`; use `\\characteristic`.")
    assert diagnostic.data == {
        "command": "\\chr",
        "kind": "retired-alias",
        "canonical": ("\\characteristic",),
    }
    assert diagnostic.fix is not None
    assert diagnostic.fix.replacement == "\\characteristic"
    assert fix_text(source, alias_context(tmp_path / "fix", {"chr": "characteristic"})).text == "The field has $\\characteristic k = p$.\n"


def test_retired_alias_of_several_meanings_offers_each_canonical_name(
    tmp_path: Path,
) -> None:
    source = "The vector has $\\di(v) = 2$.\n"

    diagnostic = next(
        diagnostic
        for diagnostic in lint_text(
            source,
            alias_context(tmp_path, {"di": ["divisorof", "divisibility"]}),
        )
        if diagnostic.rule == "tex/unknown-command"
    )

    assert diagnostic.message == ("`\\di` is a retired alias of 2 macros with different meanings; use the macro of the meaning here: `\\divisorof` or `\\divisibility`.")
    assert [suggestion.replacement for suggestion in diagnostic.suggestions] == [
        "\\divisorof",
        "\\divisibility",
    ]
    assert diagnostic.fix is None


def test_leading_argument_macro_candidate_matches_manual_expansion(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "mark.tex").write_text("\\newcommand{\\red}[1]{#1_{\\mathrm{red}}}\n")
    source = "The marked set is $x_{\\mathrm{red}}$ here.\n"

    diagnostic = next(diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/user-macro-candidates")

    assert diagnostic.data == {"candidates": ("\\red{…}",)}
    assert diagnostic.suggestions[0].replacement == "\\red{x}"
    assert source[diagnostic.column - 1 : diagnostic.end_column - 1] == "x_{\\mathrm{red}}"


def test_leading_argument_macro_candidate_reads_control_word_argument(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "mark.tex").write_text("\\newcommand{\\red}[1]{#1_{\\mathrm{red}}}\n")
    source = "The marked set is $\\alpha_{\\mathrm{red}}$ here.\n"

    diagnostic = next(diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/user-macro-candidates")

    assert diagnostic.suggestions[0].replacement == "\\red{\\alpha}"


def test_leading_argument_macro_candidate_requires_an_argument(
    tmp_path: Path,
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "mark.tex").write_text("\\newcommand{\\red}[1]{#1_{\\mathrm{red}}}\n")
    source = "A subscript with no base is $_{\\mathrm{red}}$.\n"

    assert not [diagnostic for diagnostic in lint_text(source, options(tex_context({"macro_sources": [str(macros)]}))) if diagnostic.rule == "math/user-macro-candidates"]


def test_table_reference_id_belongs_on_fenced_div() -> None:
    table = "| Name | Value |\n|:-----|------:|\n| one | 1 |\n"
    short_form = table + "\n: Measurements {#tbl:measurements}\n"
    fenced_form = "::: {#tbl:measurements}\n\n" + table + "\n: Measurements\n\n:::\n"

    flagged = [diagnostic for diagnostic in lint_text(short_form) if diagnostic.rule == "table/caption-id-on-caption"]
    accepted = [diagnostic for diagnostic in lint_text(fenced_form) if diagnostic.rule == "table/caption-id-on-caption"]

    assert [(diagnostic.line, diagnostic.data) for diagnostic in flagged] == [(5, {"identifier": "tbl:measurements"})]
    assert accepted == []

    quarto_short = table + "\n: Measurements {#tbl-measurements}\n"
    quarto_fenced = "::: {#tbl-measurements}\n\n" + table + "\nMeasurements\n\n:::\n"
    assert [(diagnostic.line, diagnostic.data) for diagnostic in lint_text(quarto_short) if diagnostic.rule == "table/caption-id-on-caption"] == [
        (5, {"identifier": "tbl-measurements"})
    ]
    assert not any(diagnostic.rule == "table/caption-id-on-caption" for diagnostic in lint_text(quarto_fenced))


def test_texstudio_core_vocabulary_needs_no_external_macro_source() -> None:
    diagnostics = lint_text(
        ("Use $\\frac{\\alpha}{R}$, $f\\colon X\\to Y$, $x\\mapsto f(x)$, $a\\le b$, $c\\ge d$, $P\\iff Q$, and $x\\gets y$.\n"),
        options({}),
    )
    assert not any(diagnostic.rule == "tex/unknown-command" for diagnostic in diagnostics)


@pytest.mark.parametrize(
    "source",
    (
        ("---\nheader-includes:\n  - \\usepackage{mathtools}\n---\nUse $x\\xmapsto{f}y$, $P\\implies Q$, and $\\operatorname{Spec}(R)$.\n"),
        ("\\usepackage{mathtools}\n\nUse $x\\xmapsto{f}y$, $P\\implies Q$, and $\\operatorname{Spec}(R)$.\n"),
    ),
)
def test_texstudio_packages_follow_pandoc_raw_tex_imports(source: str) -> None:
    diagnostics = lint_text(source, options({}))
    assert not any(diagnostic.rule == "tex/unknown-command" for diagnostic in diagnostics)


@pytest.mark.parametrize(
    ("header", "line", "fixed"),
    (
        (
            "header-includes:\n  - |\n    \\\\usepackage{dynkin-diagrams}\n",
            4,
            "header-includes:\n  - |\n    \\usepackage{dynkin-diagrams}\n",
        ),
        (
            "header-includes: \\\\usepackage[a]{b, c}\n",
            2,
            "header-includes: \\usepackage[a]{b, c}\n",
        ),
    ),
)
def test_header_includes_tex_that_pandoc_reads_as_text_is_fixed(header: str, line: int, fixed: str) -> None:
    source = f"---\n{header}---\n\nText.\n"
    diagnostics = [diagnostic for diagnostic in lint_text(source, options({})) if diagnostic.rule == "tex/header-includes-text"]
    assert [(diagnostic.severity, diagnostic.line) for diagnostic in diagnostics] == [("error", line)]
    result = fix_text(source, options({}))
    assert result.text == f"---\n{fixed}---\n\nText.\n"
    assert not any(diagnostic.rule == "tex/header-includes-text" for diagnostic in result.remaining)


def test_header_includes_text_in_a_yaml_escaped_string_is_reported_without_a_fix() -> None:
    source = '---\nheader-includes: "\\\\\\\\usepackage{x}"\n---\n\nText.\n'
    diagnostics = [diagnostic for diagnostic in lint_text(source, options({})) if diagnostic.rule == "tex/header-includes-text"]
    assert [(diagnostic.line, diagnostic.fix) for diagnostic in diagnostics] == [(2, None)]


def test_header_includes_raw_tex_is_not_reported() -> None:
    diagnostics = lint_text(
        "---\nheader-includes:\n  - \\usepackage{mathtools}\n---\n\nText.\n",
        options({}),
    )
    assert not any(diagnostic.rule == "tex/header-includes-text" for diagnostic in diagnostics)


def test_texstudio_package_command_reports_inactive_provider() -> None:
    diagnostics = [
        diagnostic
        for diagnostic in lint_text(
            "Use $x\\xmapsto{f}y$.\n",
            options({}),
        )
        if diagnostic.rule == "tex/unknown-command"
    ]
    assert len(diagnostics) == 1
    assert diagnostics[0].data == {
        "command": "\\xmapsto",
        "kind": "inactive-package",
        "providers": ("mathtools",),
    }


def test_texstudio_package_import_inside_code_is_literal() -> None:
    source = "```tex\n\\usepackage{mathtools}\n```\n\nUse $x\\xmapsto{f}y$.\n"
    diagnostics = [diagnostic for diagnostic in lint_text(source, options({})) if diagnostic.rule == "tex/unknown-command"]
    assert len(diagnostics) == 1
    assert diagnostics[0].data["kind"] == "inactive-package"


def test_texstudio_packages_can_be_supplied_as_context() -> None:
    diagnostics = lint_text(
        "Use $x\\xmapsto{f}y$.\n",
        options(tex_context({"packages": ["mathtools"]})),
    )
    assert not any(diagnostic.rule == "tex/unknown-command" for diagnostic in diagnostics)


def test_tex_vocabulary_names_the_packages_that_the_lint_accepts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The closure follows the includes of the index.

    A package in a TeX comment is not loaded.

    The lint with the same context accepts a command of an active package
    and names each provider of a command that no active package has.
    """
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "preamble.tex").write_text("\\documentclass{amsart}\n\\usepackage{mathtools}\n% \\usepackage{siunitx}\n")
    context = tex_context({"packages": ["amssymb"], "macro_sources": [str(macros)]})
    context_file = tmp_path / "context.json"
    context_file.write_text(json.dumps(context))

    arguments = ["--tex-vocabulary", "--format", "json", "--no-config"]
    assert main([*arguments, "--context", str(context_file)]) == 0
    payload = json.loads(capsys.readouterr().out)
    index = json.loads(Path(payload["index"]).read_text())
    packages = set(payload["packages"])

    assert set(index["core"]) <= packages
    assert {"amssymb", "mathtools", "class-amsart"} <= packages
    assert {"mhsetup", "amsfonts"} <= packages
    assert "siunitx" not in packages

    assert "\\xmapsto" in index["packages"]["mathtools"]["commands"]
    diagnostics = [diagnostic for diagnostic in lint_text("Use $x\\xmapsto{f}y$ and $\\SI{3}{m}$.\n", options(context)) if diagnostic.rule == "tex/unknown-command"]
    assert [diagnostic.data["command"] for diagnostic in diagnostics] == ["\\SI"]
    providers = cast(tuple[str, ...], diagnostics[0].data["providers"])
    assert "siunitx" in providers
    assert not packages & set(providers)


def test_authorial_residue_ignores_code() -> None:
    source = "TODO outside\n\n~~~text\nTODO ??? [citation needed]\n~~~\n"
    diagnostics = [item for item in lint_text(source, options({})) if item.rule == "document/authorial-residue"]
    assert len(diagnostics) == 1
    assert diagnostics[0].line == 1


def test_reference_rules_consume_context_data() -> None:
    source = "::: {.theorem .lemma #lem:wrong}\nBody.\n:::\n\nSee @thm:missing.\n"
    context: dict[str, object] = {
        "references": {
            "reference_families": ["thm", "lem", "fig"],
            "theorem_families": ["thm", "lem"],
            "family_aliases": {},
            "referenceable_div_classes": ["theorem", "lemma"],
            "proof_div_classes": ["proof", "sketch", "solution"],
            "theorem_class_to_prefix": {"theorem": "thm", "lemma": "lem"},
            "snapshot": {
                "definitions": [
                    {
                        "key": "lem:wrong",
                        "family": "lem",
                        "sourceKind": "theorem-div",
                        "classes": ["theorem", "lemma"],
                        "range": {"from": 24, "to": 34},
                    }
                ],
                "occurrences": [
                    {
                        "key": "thm:missing",
                        "family": "thm",
                        "range": {
                            "from": source.index("@thm:missing"),
                            "to": source.index("@thm:missing") + 12,
                        },
                    }
                ],
            },
            "resolutions": {
                "lem:wrong": {"status": "resolved"},
                "thm:missing": {"status": "missing"},
            },
        }
    }
    rules = {diagnostic.rule for diagnostic in lint_text(source, options(context))}
    assert "reference/multiple-theorem-classes" in rules
    assert "reference/class-family-mismatch" in rules
    assert "reference/missing-workspace-definition" in rules


THEOREM_REFERENCES: dict[str, object] = {
    "reference_families": ["thm", "qst"],
    "theorem_families": ["thm", "qst"],
    "family_aliases": {},
    "referenceable_div_classes": ["theorem", "question"],
    "proof_div_classes": ["proof"],
    "theorem_class_to_prefix": {"theorem": "thm", "question": "qst"},
}


def test_a_block_id_with_an_unknown_prefix_is_reported_with_the_references_to_it(tmp_path: Path) -> None:
    """Nothing can refer to `#q:main`: the fault is the ID and not the bibliography."""
    bibliography = tmp_path / "references.bib"
    bibliography.write_text(KNOWN_BIB)
    context: dict[str, object] = {
        "references": {
            **THEOREM_REFERENCES,
            "bibliographies": [str(bibliography)],
            "misnamed_labels": {"q:far": {"documentPath": "far.md", "corrected": "qst:far"}},
        }
    }
    source = "::: {.question #q:main}\nWhy?\n:::\n\nBy @q:main and [@FS86; @q:far, p. 2], not @q:mainly.\n"
    diagnostics = [item for item in lint_text(source, options(context)) if item.rule.startswith(("reference/", "citation/missing"))]
    line = source.splitlines()[4]
    found = [(item.rule, item.line, item.column - 1, [fix.replacement for fix in item.suggestions]) for item in diagnostics]
    mismatch = "reference/class-family-mismatch"
    assert found == [
        (mismatch, 1, source.index("#q:main"), ["#qst:main"]),
        (mismatch, 5, line.index("@q:main"), ["@qst:main"]),
        (mismatch, 5, line.index("@q:far"), ["@qst:far"]),
        ("citation/missing-bibliography-entry", 5, line.index("@q:mainly"), []),
    ]
    assert "line 1" in diagnostics[1].message
    assert "far.md" in diagnostics[2].message


def test_a_term_of_a_block_is_no_work_of_the_bibliography(tmp_path: Path) -> None:
    """`@{term:thm:x/y}` names a term that a block declares, here or in another document."""
    bibliography = tmp_path / "references.bib"
    bibliography.write_text(KNOWN_BIB)
    source = "By @{term:thm:here/one}, @{term:thm:far}, @{term:thm:far/two}, @{term:thm:far/tow}, @{term:thm:gone/x} and @{term:q:far/two}.\n"
    gone = source.index("@{term:thm:gone/x}")
    context: dict[str, object] = {
        "references": {
            **THEOREM_REFERENCES,
            "term_prefix": "term:",
            "bibliographies": [str(bibliography)],
            "misnamed_labels": {"q:far": {"documentPath": "far.md", "corrected": "qst:far"}},
            "terms": {"thm:far": ["", "two"]},
            "resolutions": {"thm:here": {"status": "resolved"}, "thm:far": {"status": "resolved"}, "thm:gone": {"status": "missing"}},
            "snapshot": {
                "definitions": [{"key": "thm:here", "terms": [{"selector": ""}, {"selector": "one"}], "range": {"from": 0, "to": 0}}],
                "occurrences": [
                    {
                        "key": "thm:gone",
                        "family": "thm",
                        "wrapper": {"before": "@{term:", "after": "/x}"},
                        "range": {"from": gone, "to": gone + len("@{term:thm:gone/x}")},
                    }
                ],
            },
        }
    }
    diagnostics = [item for item in lint_text(source, options(context)) if item.rule.startswith(("reference/", "citation/"))]
    found = {(item.rule, item.column - 1, tuple(fix.replacement for fix in item.suggestions)) for item in diagnostics}
    missing = "reference/missing-workspace-definition"
    assert found == {
        (missing, source.index("@{term:thm:far/tow}"), ("@{term:thm:far/two}",)),
        (missing, gone, ()),
        ("reference/class-family-mismatch", source.index("@{term:q:far/two}"), ("@{term:qst:far/two}",)),
    }


def test_an_undefined_key_of_a_tex_command_is_replaced_alone() -> None:
    source = "By \\cref{lem:a,thm:main-claim}.\n"
    start = source.index("thm:main-claim")
    context: dict[str, object] = {
        "references": {
            "reference_families": ["thm", "lem"],
            "resolutions": {"lem:a": {"status": "resolved"}, "thm:main": {"status": "resolved"}, "thm:main-claim": {"status": "missing"}},
            "snapshot": {
                "definitions": [],
                "occurrences": [
                    {"key": "thm:main-claim", "family": "thm", "wrapper": {"before": "", "after": ""}, "range": {"from": start, "to": start + len("thm:main-claim")}},
                ],
            },
        }
    }
    found = [item for item in lint_text(source, options(context)) if item.rule == "reference/missing-workspace-definition"]
    assert [item.column - 1 for item in found] == [start]
    assert found[0].message == "Undefined reference `thm:main-claim`. Did you mean `thm:main`?"
    assert [fix.replacement for fix in found[0].suggestions] == ["thm:main"]


def test_a_latex_document_is_checked_against_the_facts_of_the_host_alone() -> None:
    source = "# % \\ref{main-clam} @thm:x [[no]]\n$\\undefined\n"
    start = source.index("main-clam")
    context: dict[str, object] = {
        "references": {
            "reference_families": ["thm"],
            "resolutions": {"main-claim": {"status": "resolved"}, "main-clam": {"status": "missing"}},
            "snapshot": {
                "definitions": [],
                "occurrences": [
                    {"key": "main-clam", "family": "", "wrapper": {"before": "", "after": ""}, "range": {"from": start, "to": start + len("main-clam")}},
                ],
            },
        }
    }
    found = lint_text(source, options(context), tex_source=True)
    assert [(item.rule, item.column - 1) for item in found] == [("reference/missing-workspace-definition", start)]
    assert found[0].message == "Undefined reference `main-clam`. Did you mean `main-claim`?"
    assert [fix.replacement for fix in found[0].suggestions] == ["main-claim"]


def test_a_block_id_without_a_prefix_is_an_ordinary_anchor() -> None:
    source = "::: {.theorem #main-result}\nBody.\n:::\n\n::: {.theorem #thm:main}\nBody.\n:::\n"
    diagnostics = lint_text(source, options({"references": THEOREM_REFERENCES}))
    assert all(item.rule != "reference/class-family-mismatch" for item in diagnostics)


def test_reference_div_semantics_are_derived_from_pandoc_ast() -> None:
    source = "::: {.proof .lemma #lem:proof-conflict}\nProof and lemma conflict.\n:::\n\n::: {.note #thm:untyped}\nUntyped theorem id.\n:::\n"
    context: dict[str, object] = {
        "references": {
            "reference_families": ["thm", "lem"],
            "theorem_families": ["thm", "lem"],
            "family_aliases": {},
            "referenceable_div_classes": ["theorem", "lemma"],
            "proof_div_classes": ["proof", "sketch", "solution"],
            "theorem_class_to_prefix": {"theorem": "thm", "lemma": "lem"},
            "snapshot": {"definitions": [], "occurrences": []},
            "resolutions": {},
        }
    }
    diagnostics = lint_text(source, options(context))
    rules = {item.rule for item in diagnostics}
    assert "reference/theorem-proof-class-conflict" in rules
    assert "reference/proof-id-no-target" in rules
    assert "reference/missing-theorem-class" in rules


def test_duplicate_workspace_definition_lists_all_sites() -> None:
    source = "::: {.theorem #thm:dup}\nBody.\n:::\n"
    start = source.index("#thm:dup")
    definition = {
        "key": "thm:dup",
        "family": "thm",
        "sourceKind": "theorem-div",
        "classes": ["theorem"],
        "range": {"from": start, "to": start + len("#thm:dup")},
    }
    context: dict[str, object] = {
        "references": {
            "reference_families": ["thm"],
            "theorem_families": ["thm"],
            "family_aliases": {},
            "referenceable_div_classes": ["theorem"],
            "proof_div_classes": ["proof"],
            "theorem_class_to_prefix": {"theorem": "thm"},
            "snapshot": {"definitions": [definition], "occurrences": []},
            "resolutions": {
                "thm:dup": {
                    "status": "duplicate",
                    "definitions": [
                        {**definition, "documentPath": "/a.md"},
                        {**definition, "documentPath": "/b.md"},
                    ],
                }
            },
        }
    }
    diagnostic = next(item for item in lint_text(source, options(context)) if item.rule == "reference/duplicate-workspace-definition")
    assert set(cast(list[str], diagnostic.data["definition_paths"])) == {
        "/a.md",
        "/b.md",
    }


def test_missing_reference_reports_real_cross_family_match() -> None:
    source = "See @eq:main.\n"
    start = source.index("@eq:main")
    context: dict[str, object] = {
        "references": {
            "reference_families": ["eq", "fig"],
            "theorem_families": [],
            "family_aliases": {},
            "referenceable_div_classes": [],
            "proof_div_classes": [],
            "theorem_class_to_prefix": {},
            "snapshot": {
                "definitions": [],
                "occurrences": [
                    {
                        "key": "eq:main",
                        "family": "eq",
                        "range": {"from": start, "to": start + len("@eq:main")},
                    }
                ],
            },
            "resolutions": {
                "eq:main": {"status": "missing"},
                "fig:main": {
                    "status": "resolved",
                    "definition": {"key": "fig:main"},
                },
            },
        }
    }
    diagnostic = next(item for item in lint_text(source, options(context)) if item.rule == "reference/missing-workspace-definition")
    assert diagnostic.data["key"] == "eq:main"
    assert diagnostic.data["same_family_candidates"] == ()
    assert diagnostic.data["cross_family_candidates"] == ("fig:main",)


KNOWN_BIB = "@article{FS86, author={Friedman, Robert and Scattone, Francesco}, title={Type {III} degenerations of {K3} surfaces}, journal={Invent. Math.}, year={1986}}\n"


def test_missing_citations_are_checked_against_the_host_bibliography_files(
    tmp_path: Path,
) -> None:
    bibliography = tmp_path / "references.bib"
    bibliography.write_text(KNOWN_BIB)
    source = "See [@FS86; @Missing; @thm:main].\n"
    context: dict[str, object] = {
        "references": {
            "reference_families": ["thm"],
            "theorem_families": ["thm"],
            "family_aliases": {},
            "bibliographies": [str(bibliography)],
        }
    }
    diagnostics = lint_text(source, options(context))
    rules = {item.rule for item in diagnostics}
    assert "citation/mixed-reference-types" in rules
    missing = [item.data for item in diagnostics if item.rule == "citation/missing-bibliography-entry"]
    assert missing == [{"key": "Missing"}]


def test_a_document_without_a_citation_needs_no_bibliography(tmp_path: Path) -> None:
    broken = tmp_path / "broken.bib"
    broken.write_text("@article{Nikulin80, author={")
    context = options({"references": {"bibliographies": [str(broken)], "reference_families": ["thm"]}})
    assert all(item.rule != "citation/missing-bibliography-entry" for item in lint_text("See @thm:main.\n", context))


@pytest.mark.parametrize("content", [None, "@article{Nikulin80, author={"])
def test_a_bibliography_that_cannot_be_read_is_a_finding_and_the_rest_is_checked(tmp_path: Path, content: str | None) -> None:
    """The document is not at fault: its other findings must still reach the author."""
    bibliography = tmp_path / "references.bib"
    if content is not None:
        bibliography.write_text(content)
    context = options({"references": {"bibliographies": [str(bibliography)]}})
    diagnostics = lint_text("# One\n\n### Three\n\nSee @Nikulin80 and @Kon97.\n", context)
    assert [(item.rule, item.line, item.severity) for item in diagnostics if item.rule.startswith("citation/")] == [("citation/unreadable-bibliography", 5, "error")]
    assert "heading/increment" in {item.rule for item in diagnostics}


def test_a_missing_bibliography_is_reported_once_where_the_metadata_names_it(tmp_path: Path) -> None:
    document = tmp_path / "talk.md"
    context = options({"references": {"bibliographies": [str(tmp_path / "references.bib")]}})
    source = "---\nbibliography: ./references.bib\n---\n\nSee @Nikulin80.\n"
    diagnostics = lint_text(source, context, source_path=document)
    assert [(item.rule, item.line) for item in diagnostics] == [("pandoc/missing-resource", 2)]


def test_a_macro_that_sets_wide_space_is_no_candidate_for_the_same_text_without_it(tmp_path: Path) -> None:
    macros = tmp_path / "defs.tex"
    macros.write_text("\\newcommand{\\qtext}[1]{{\\quad \\operatorname{#1} \\quad}}\n")
    context = options(tex_context({"macro_sources": [str(macros)]}))

    def candidates(source: str) -> list[str]:
        return [suggestion.replacement for item in lint_text(source, context) if item.rule == "math/user-macro-candidates" for suggestion in item.suggestions]

    assert candidates("Let $\\operatorname{Prim}(X)$.\n") == []
    assert candidates("Let $A \\quad \\operatorname{and} \\quad B$.\n") == ["\\qtext{and}"]


def test_document_bibliography_metadata_is_read_relative_to_the_document(
    tmp_path: Path,
) -> None:
    (tmp_path / "bib").mkdir()
    (tmp_path / "bib" / "references.bib").write_text(KNOWN_BIB)
    document = tmp_path / "chapter.md"
    source = "---\nbibliography: bib/references.bib\n---\n\nFollowing @FS86 and @FS87.\n"
    missing = [item.data for item in lint_text(source, options({}), source_path=document) if item.rule == "citation/missing-bibliography-entry"]
    assert missing == [{"key": "FS87"}]


def test_editing_the_bibliography_file_changes_the_known_keys(tmp_path: Path) -> None:
    bibliography = tmp_path / "references.bib"
    bibliography.write_text(KNOWN_BIB)
    context: dict[str, object] = {"references": {"bibliographies": [str(bibliography)]}}
    source = "Following @Nikulin80.\n"

    def missing() -> list[str]:
        return [item.rule for item in lint_text(source, options(context)) if item.rule == "citation/missing-bibliography-entry"]

    assert missing() == ["citation/missing-bibliography-entry"]
    bibliography.write_text(KNOWN_BIB + "@article{Nikulin80, author={Nikulin, V. V.}, title={Integral forms}, " + "journal={Izv.}, year={1980}}\n")
    assert missing() == []


def test_an_authored_citation_form_cites_the_work_of_its_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    filters = tmp_path / ".pandoc" / "filters"
    filters.mkdir(parents=True)
    (filters / "citation-forms.json").write_text(json.dumps([{"pattern": "^stacks[-]([A-Z0-9]{4})$", "key": "The25"}]))
    bibliography = tmp_path / "references.bib"
    context: dict[str, object] = {"references": {"bibliographies": [str(bibliography)]}}

    def missing() -> list[object]:
        diagnostics = lint_text("See [@stacks-04WM; @stacks-04].\n", options(context))
        return [item.data["key"] for item in diagnostics if item.rule == "citation/missing-bibliography-entry"]

    bibliography.write_text(KNOWN_BIB)
    assert missing() == ["stacks-04WM", "stacks-04"]
    bibliography.write_text("@online{The25, title={The {Stacks} project}, year={2025}}\n")
    assert missing() == ["stacks-04"]


def test_tikz_compile_diagnostic_is_extension_context() -> None:
    diagnostics = lint_text(
        "Text.\n",
        options(compiler_context([{"from": 0, "to": 4, "message": "TikZ compilation failed: bad macro"}])),
    )
    finding = next(item for item in diagnostics if item.rule == "tikz/compile-error")
    assert finding.severity.value == "error"
    assert finding.line == 1


def test_cli_config_loads_relative_macro_sources(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    macros = tmp_path / "macros"
    macros.mkdir()
    (macros / "project.tex").write_text("\\newcommand{\\ProjectMacro}{\\mathbb{P}}\n")
    document = tmp_path / "paper.md"
    document.write_text("Use $\\ProjectMacro + \\mathbb{P} + \\DefinitelyMissing$.\n")
    config = tmp_path / "flowmark.toml"
    config.write_text('[lint.context.tex]\nmacro_sources = ["macros"]\npackages = ["amssymb"]\n')

    assert main(["--format", "json", "--exit-zero", str(document)]) == 0
    payload = json.loads(capsys.readouterr().out)
    diagnostics = payload["files"][0]["diagnostics"]
    unknown = [item for item in diagnostics if item["rule"] == "tex/unknown-command"]
    assert len(unknown) == 1
    assert unknown[0]["data"] == {"command": "\\DefinitelyMissing", "kind": "unknown"}
    assert any(item["rule"] == "math/user-macro-candidates" and item["data"] == {"candidates": ["\\ProjectMacro"]} for item in diagnostics)


def wikilink_context(resolutions: dict[str, object]) -> dict[str, object]:
    return {"wikilinks": {"resolutions": resolutions}}


def test_wikilinks_report_by_the_host_resolution() -> None:
    source = "See [[../a/cusp-chain.md#Main result|the chain]], [[notes]], [[moduli]] and [[halphen]].\n"
    diagnostics = lint_text(
        source,
        options(
            wikilink_context(
                {
                    "../a/cusp-chain.md": {
                        "status": "resolved",
                        "path": "/w/a/cusp-chain.md",
                        "canonical": "cusp-chain",
                        "relative": True,
                    },
                    "notes": {"status": "missing"},
                    "moduli": {
                        "status": "ambiguous",
                        "candidates": [
                            {"path": "/w/a/moduli.md", "canonical": "a/moduli"},
                            {"path": "/w/b/moduli.md", "canonical": "b/moduli"},
                        ],
                    },
                    "halphen": {
                        "status": "resolved",
                        "path": "/w/halphen.md",
                        "canonical": "halphen",
                        "relative": False,
                    },
                }
            )
        ),
        source_path=Path("/w/c/doc.md"),
    )
    by_rule = {diagnostic.rule: diagnostic for diagnostic in diagnostics if diagnostic.rule.startswith("link/")}
    assert set(by_rule) == {
        "link/relative-wikilink",
        "link/missing-wikilink-target",
        "link/ambiguous-wikilink",
    }

    relative = by_rule["link/relative-wikilink"]
    assert [s.replacement for s in relative.suggestions] == ["cusp-chain"]
    assert relative.fix == relative.suggestions[0]
    assert by_rule["link/ambiguous-wikilink"].fix is None
    assert source[relative.column - 1 : relative.end_column - 1] == "../a/cusp-chain.md"

    ambiguous = by_rule["link/ambiguous-wikilink"]
    assert ambiguous.severity.value == "error"
    assert [s.replacement for s in ambiguous.suggestions] == ["a/moduli", "b/moduli"]
    assert source[ambiguous.column - 1 : ambiguous.end_column - 1] == "moduli"

    missing = by_rule["link/missing-wikilink-target"]
    assert source[missing.column - 1 : missing.end_column - 1] == "notes"


def test_wikilink_ambiguous_resolution_requires_candidates() -> None:
    with pytest.raises(KeyError, match="candidates"):
        lint_text(
            "See [[moduli]].\n",
            options(wikilink_context({"moduli": {"status": "ambiguous"}})),
        )


def test_wikilinks_without_host_context_report_nothing() -> None:
    diagnostics = lint_text(
        "See [[../a/cusp-chain.md#Main result|the chain]] and [[notes]].\n",
        options({}),
        source_path=Path("/w/c/doc.md"),
    )
    assert [d.rule for d in diagnostics if d.rule.startswith("link/")] == []


def test_macro_declaration_in_indented_code_is_literal() -> None:
    source = "    \\newcommand{\\LiteralMacroWitness}{x}\n\n\\newcommand{\\AuthoredMacroWitness}{y}\n\nUse $\\LiteralMacroWitness + \\AuthoredMacroWitness$.\n"
    unknown = [item.data for item in lint_text(source) if item.rule == "tex/unknown-command"]
    assert unknown == [{"command": "\\LiteralMacroWitness", "kind": "unknown"}]
