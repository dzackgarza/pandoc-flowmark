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


def test_family_and_work_from_one_isolated_pandoc_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Path.home() / ".pandoc/filters"
    if not (source / "authoring.py").exists():
        pytest.skip("requires the Pandoc authoring installation")
    root = tmp_path / ".pandoc/filters"
    root.mkdir(parents=True)
    (root / "authoring.py").write_bytes((source / "authoring.py").read_bytes())
    catalog = json.loads((source / "authoring.json").read_text())
    catalog["theorems"].append({
        "prefix": "trial", "displayName": "Trial", "divClass": "trialblock", "group": "result",
    })
    (root / "authoring.json").write_text(json.dumps(catalog))
    forms = json.loads((source / "citation-forms.json").read_text())
    forms[0]["key"] = "FS86"
    (root / "citation-forms.json").write_text(json.dumps(forms))
    monkeypatch.setenv("HOME", str(tmp_path))
    bib = tmp_path / "works.bib"
    bib.write_text(KNOWN_BIB)
    context = {"references": {"bibliographies": [str(bib)], "reference_families": ["other"]}}
    document = "See @trial:a, @stacks-04WM, @trials:a, and @stacks-04Wm.\n"
    errors = [item.message for item in lint_text(document, options(context))
              if item.rule == "citation/missing-bibliography-entry"]
    assert len(errors) == 2
    assert "@trials:a" in errors[0] and "@stacks-04Wm" in errors[1]


def test_semantic_term_source_and_live_overlays() -> None:
    if not (Path.home() / ".pandoc/filters/authoring.py").exists():
        pytest.skip("requires the Pandoc authoring installation")

    def errors(source: str, data: dict[str, object]) -> list[str]:
        findings = [item for item in lint_text("Intro.\n\n" + source, options({"references": data}))
                    if item.rule == "reference/semantic-term"]
        assert all(item.line == 3 and item.column == 1 for item in findings)
        return [item.message for item in findings]

    use = "@{term:def:a/many}"
    local = '\n\n::: {.definition #def:a defines="Blue bird; many|Blue birds"}\nText\n:::\n'
    assert not errors(use + local, {})
    short = local.replace(".definition", ".def")
    assert not errors(use + short.replace("Blue birds", "Blue birds; many|Blue birds"), {})
    assert "ambiguous" in errors(use + short.replace("Blue birds", "Blue birds; many|Birds"), {})[0]
    assert "undeclared" in errors("@{term:def:a/}" + short, {})[0]
    assert not errors(use, {"terms": {"def:a": ["", "many"]}})
    assert "undeclared term form" in errors(use, {"terms": {"def:a": ["", "new"]}})[0]
    assert "unknown defining block" in errors(use, {"terms": {}})[0]
    assert "unavailable" in errors(use, {})[0]
    assert "bare" in errors("[" + use + "; @work]", {})[0]


def test_semantic_term_rejects_wrappers_and_raw_tex_at_the_use() -> None:
    if not (Path.home() / ".pandoc/filters/authoring.py").exists():
        pytest.skip("requires the Pandoc authoring installation")
    term = "@{term:def:a/many}"
    source = (
        f"`{term}` and {term}.\n\n"
        f"A *phrase containing {term}* and [{term}](https://example.com).\n\n"
        f"Use ${term}$ or $@term:def:a/many$.\n"
    )
    context = options({"references": {"terms": {"def:a": ["", "many"]}}})
    errors = [d for d in lint_text(source, context) if d.rule == "reference/semantic-term"]
    assert [(d.line, d.column, source.splitlines()[d.line - 1][d.column - 1:d.end_column - 1])
            for d in errors] == [
        (3, 22, term), (3, 47, term), (5, 6, term), (5, 30, "@term:def:a/many"),
    ]
    assert all("wrapper" in d.message for d in errors[:2])
    assert all("raw TeX" in d.message for d in errors[2:])


def test_pandoc_citation_forms_require_the_work_and_preserve_the_authored_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    catalog = tmp_path / ".pandoc" / "filters" / "citation-forms.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps([{
        "pattern": "^part[-]([A-Z][0-9])$", "key": "FS86", "label": "Part ", "url": "https://example.org/p/",
    }]))
    bibliography = tmp_path / "works.bib"
    bibliography.write_text(KNOWN_BIB)
    context = {"references": {"bibliographies": [str(bibliography)]}}
    source = "See [@part-A1; @part-a1; @part-A12].\n"

    def missing() -> list[str]:
        return [item.message for item in lint_text(source, options(context))
                if item.rule == "citation/missing-bibliography-entry"]

    errors = missing()
    assert len(errors) == 2
    assert "`@part-a1`" in errors[0] and "`@part-A12`" in errors[1]
    bibliography.write_text(KNOWN_BIB.replace("FS86", "part-A1"))
    assert "`@part-A1` requires `@FS86`" in missing()[0]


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
