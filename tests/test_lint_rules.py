"""Coverage for Flowmark's explicit Pandoc-aware lint rule layer."""

from __future__ import annotations

from pathlib import Path

import pytest

from flowmark.lint import LintOptions, StyleRule, lint_text


def rule_ids(text: str, *, options: LintOptions | None = None, source_path: Path | None = None) -> set[str]:
    return {diagnostic.rule for diagnostic in lint_text(text, options, source_path=source_path)}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("# H1\n\n### H3\n", "heading/increment"),
        ("## Same\n\nText\n\n## Same\n", "heading/duplicate"),
        ("# A\n\n# B\n", "heading/multiple-h1"),
        ("[x]: /a\n[x]: /b\n\n[x][]\n", "reference/duplicate-definition"),
        ("[text]()\n", "link/empty-destination"),
        ("![](image.png)\n", "accessibility/image-alt"),
        ("[click here](https://example.com)\n", "link/non-descriptive-text"),
        ("# Heading\n\n[bad](#missing)\n", "link/invalid-fragment"),
        ("[^unused]: note\n", "footnote/unused-definition"),
        ("Text[^x].\n\n[^x]: one\n[^x]: two\n", "footnote/duplicate-definition"),
        ("---\ntitle: A\ntitle: B\n---\n\nText\n", "frontmatter/duplicate-key"),
        ("---\ntitle: [oops\n---\n\nText\n", "frontmatter/malformed-flow"),
        ("```\ncode\n```\n", "code/missing-language"),
        ("```python\n\tx=1\n```\n", "code/hard-tab"),
        (
            '```tikzcd{-- id="liftable-subgroup-pullback"--}{note}\nA\n```\n',
            "tikz/fence-attributes",
        ),
        ("# A {#x}\n\n# B {#x}\n", "pandoc/duplicate-identifier"),
        ("::: theorem\nText\n", "pandoc/unclosed-fenced-div"),
        (
            "::: {.theorem}\n## Heading inside div\n:::\n",
            "structure/heading-in-fenced-div",
        ),
        (
            ":::: {.theorem}\n\n::: {.proof}\nText.\n:::\n::::\n",
            "structure/nested-fenced-div",
        ),
        ("Inline $x_i_j$.\n", "math/repeated-subscript"),
        ("Inline $x^2^3$.\n", "math/repeated-superscript"),
        ("Inline $y^{2}^\\alpha$.\n", "math/repeated-superscript"),
        ("Inline $x_{i$.\n", "math/unclosed-group"),
        ("Inline $x_i}$.\n", "math/unmatched-group-close"),
        ("Inline $\\left(x$.\n", "math/unclosed-left"),
        ("Inline $x\\right)$.\n", "math/unmatched-right"),
        ("Inline $A \\subseteq B$.\n", "math/subset-notation"),
        ("Inline $A \\subset B$.\n", "math/subset-notation"),
        ("Inline $A \\subsetneq B$.\n", "math/subset-notation"),
        ("Inline $B \\supseteq A$.\n", "math/subset-notation"),
        ("Inline $B \\supset A$.\n", "math/subset-notation"),
        ("Inline $A \\cap B$.\n", "math/set-operation-notation"),
        ("Inline $A \\cup B$.\n", "math/set-operation-notation"),
        ("Inline $\\bigcup_i U_i$.\n", "math/set-operation-notation"),
        ("Inline $A \\setminus B$.\n", "math/set-operation-notation"),
        ("Inline $A \\union_X B$.\n", "math/set-operation-notation"),
        ("Inline $A \\intersect_X B$.\n", "math/set-operation-notation"),
        ("Inline $Hom_R(M,N)$.\n", "math/bare-operator"),
        ("$$\nSpec R \\to Proj S\n$$\n", "math/bare-operator"),
    ],
)
def test_default_rules_cover_common_structural_and_semantic_failures(source: str, expected: str) -> None:
    assert expected in rule_ids(source)


def test_semantic_diagnostics_do_not_depend_on_formatter_spelling() -> None:
    diagnostics = lint_text("Use _emphasis_.\n\n# Heading\n\n[bad](#missing)\n")
    assert {d.rule for d in diagnostics} == {"link/invalid-fragment"}


@pytest.mark.parametrize(
    "source",
    [
        "[text][missing]\n",
        "[unused]: /target\n",
        "Text[^missing].\n",
        "Text\n```python\nx=1\n```\nAfter\n",
        "Text\n| a | b |\n| --- | --- |\n| x | y |\nAfter\n",
    ],
)
def test_default_linter_does_not_invent_structure_pandoc_did_not_report(
    source: str,
) -> None:
    assert lint_text(source) == []


@pytest.mark.parametrize(
    "source",
    [
        "```tikzcd\nA\n```\n",
        "```{.tikzcd #diagram}\nA\n```\n",
        "~~~{.tikz #diagram}\nA\n~~~\n",
        "~~~tikz\nA\n~~~\n",
        "```{.python #example}\nprint('ok')\n```\n",
        '````markdown\n```tikzcd{-- id="literal"--}\nA\n```\n````\n',
    ],
)
def test_tikz_fence_attributes_rule_accepts_bare_and_literal_nearby_forms(
    source: str,
) -> None:
    assert "tikz/fence-attributes" not in rule_ids(source)


@pytest.mark.parametrize(
    "opener",
    [
        '```tikzcd{-- id="diagram"--}{annotation}',
        '```tikzcd id="diagram"',
        '~~~tikz title="diagram"',
    ],
)
def test_tikz_fence_attributes_rule_rejects_malformed_openers_without_discarding_metadata(
    opener: str,
) -> None:
    source = f"{opener}\nA\n{opener[:3]}\n"
    findings = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "tikz/fence-attributes"]
    assert len(findings) == 1
    assert findings[0].line == 1
    assert findings[0].column == 1
    assert findings[0].severity == "error"
    assert findings[0].fix is None
    assert not findings[0].suggestions


@pytest.mark.parametrize(
    "source",
    [
        "$$\\begin{tikzcd} A \\arrow[r] & B \\end{tikzcd}$$\n",
    ],
)
def test_tikz_environment_wrappers_are_rejected(source: str) -> None:
    diagnostics = [item for item in lint_text(source) if item.rule == "tikz/environment-wrapper"]
    assert len(diagnostics) == 1
    assert diagnostics[0].severity.value == "error"


def test_tikz_environment_text_inside_literal_code_is_not_reclassified() -> None:
    source = "```latex\n\\begin{tikzcd} A \\end{tikzcd}\n```\n"
    assert "tikz/environment-wrapper" not in rule_ids(source)
    assert "tikz/environment-wrapper" not in rule_ids("\\begin{tikzpicture}\n\\draw (0,0) -- (1,1);\n\\end{tikzpicture}\n")


def test_short_inline_safe_display_math_warns() -> None:
    findings = [item for item in lint_text("$$x=y$$\n") if item.rule == "math/display-economy"]
    assert len(findings) == 1
    assert findings[0].severity.value == "warning"
    assert findings[0].fix is None


@pytest.mark.parametrize(
    "source",
    [
        "Use $0\\too A\\too B\\too0$.\n",
        "The exact sequence $A\\xrightarrow{f}B\\xrightarrow{g}C$ controls the obstruction.\n",
        "The cokernel sequence $A\\injects B\\twoheadrightarrow C$ defines the quotient.\n",
    ],
)
def test_inline_structural_sequences_are_rejected(source: str) -> None:
    findings = [item for item in lint_text(source) if item.rule == "math/structural-sequence-display"]
    assert len(findings) == 1
    assert findings[0].severity.value == "error"


def test_single_inline_arrow_is_not_a_structural_sequence() -> None:
    assert "math/structural-sequence-display" not in rule_ids("The morphism $A\\xrightarrow{f}B$ is monic.\n")


def test_arrow_chain_inside_kernel_is_not_reclassified_by_prior_sequence_prose() -> None:
    source = "Tensor the cokernel sequence with $\\QQ$.\nThe universal property gives $X\\isoto\\ker\\qty{A\\too B\\too C}$.\n"
    assert "math/structural-sequence-display" not in rule_ids(source)


@pytest.mark.parametrize(
    "source",
    [
        "$$\\sum_i x_i$$\n",
        "$$\\begin{aligned}x&=y\\\\z&=w\\end{aligned}$$\n",
        "$$x=y\\tag{1}$$\n",
        "$$x=y$$ {#eq:xy}\n",
        "$$\\begin{pmatrix}a&b\\\\c&d\\end{pmatrix}$$\n",
        "$$\nx=y\nz=w\n$$\n",
        "$$" + "x_1+" * 20 + "x_0$$\n",
        "$$0\\too A\\too B\\too0$$\n",
        "The exact sequence\n$$A\\xrightarrow{f}B\\xrightarrow{g}C$$\nis exact.\n",
        "The cokernel sequence\n$$A\\injects B\\twoheadrightarrow C$$\ncontrols the quotient.\n",
    ],
)
def test_structured_or_large_display_math_does_not_warn_for_economy(
    source: str,
) -> None:
    assert "math/display-economy" not in rule_ids(source)


@pytest.mark.parametrize(
    "source",
    [
        "::: {.theorem}\nStatement.\n\n::: {.proof}\nProof.\n:::\n:::\n",
        "::: {.definition}\nDefinition.\n\n::: {.example}\nExample.\n:::\n:::\n",
        "::: {.proposition}\nStatement.\n\\begin{proof}\nProof.\n\\end{proof}\n:::\n",
        "::: {.theorem}\nStatement.\n\nProof. This is the proof.\n:::\n",
    ],
)
def test_statement_boundary_rule_flags_local_structural_violations(source: str) -> None:
    assert "structure/statement-boundary" in rule_ids(source)


@pytest.mark.parametrize(
    "source",
    [
        "::: {.theorem}\nStatement.\n:::\n\n::: {.proof}\nProof.\n:::\n",
        "::: {.example}\nExample.\n:::\n",
        "::: {.definition}\n```text\nProof. literal marker\n```\n:::\n",
    ],
)
def test_statement_boundary_rule_accepts_separate_or_literal_structure(
    source: str,
) -> None:
    assert "structure/statement-boundary" not in rule_ids(source)


@pytest.mark.parametrize(
    "phrase",
    [
        "The mixed terms vanish.",
        "The remaining terms vanish.",
        "The radical vanishes.",
        "The map is natural.",
    ],
)
def test_untyped_vague_claims_warn_without_a_math_referent(phrase: str) -> None:
    assert "prose/untyped-vague-claim" in rule_ids(phrase + "\n")


def test_vague_claim_with_math_referent_in_clause_is_accepted() -> None:
    source = "The mixed terms vanish for $b(x,y)$. The map is natural for $f:X\\to Y$.\n"
    assert "prose/untyped-vague-claim" not in rule_ids(source)


@pytest.mark.parametrize(
    "phrase",
    [
        "The inclusion is injective.",
        "The natural map is surjective.",
        "The induced map is finite.",
        "The restriction is an isomorphism.",
        "The carrier morphism is proper.",
    ],
)
def test_adjectival_map_prose_warns_without_a_typed_arrow(phrase: str) -> None:
    assert "prose/untyped-map-reference" in rule_ids(phrase + "\n")


def test_adjectival_map_prose_with_nearby_typed_arrow_is_accepted() -> None:
    source = "The inclusion $i:A\\hookrightarrow B$ is injective.\n"
    assert "prose/untyped-map-reference" not in rule_ids(source)


@pytest.mark.parametrize(
    "source",
    [
        "#Heading\n",
        "(text)[https://example.com]\n",
        "[text](https://example.com]\n",
        "Use * text * here.\n",
        "# A {#x .foo\n",
        "```python\ncode\n",
        "\\begin{align}\nx &= y\n",
        "\\begin{align}\nx &= y\n\\end{equation}\n",
        "\\end{align}\n",
    ],
)
def test_pandoc_prose_is_not_reclassified_as_failed_syntax(source: str) -> None:
    assert lint_text(source) == []


def test_pandoc_allows_atx_heading_levels_above_six() -> None:
    assert lint_text("####### Heading\n") == []


def test_heading_inside_nested_fenced_div_is_structural_rule_at_any_level() -> None:
    source = "# Outside\n\n::: {.definition}\n::: {.proof}\n####### Deep heading\n:::\n:::\n"
    findings = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "structure/heading-in-fenced-div"]
    assert len(findings) == 1
    assert findings[0].line == 5


def test_heading_lookalike_in_code_fence_inside_div_is_not_a_heading_rule() -> None:
    source = "::: {.example}\n~~~markdown\n## Literal heading example\n~~~\n:::\n"
    assert "structure/heading-in-fenced-div" not in rule_ids(source)


def test_nested_fenced_div_warns_on_inner_opener() -> None:
    source = ":::: {.definition}\nOuter.\n\n::: {.proof}\nInner.\n:::\n::::\n"
    findings = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "structure/nested-fenced-div"]
    assert len(findings) == 1
    assert findings[0].line == 4
    assert findings[0].column == 1


def test_each_nested_div_beyond_top_level_warns() -> None:
    source = "::::: {.outer}\n\n:::: {.middle}\n\n::: {.inner}\nText.\n:::\n::::\n:::::\n"
    findings = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "structure/nested-fenced-div"]
    assert [finding.line for finding in findings] == [3, 5]


def bold_label_findings(source: str) -> list[tuple[int, int, str]]:
    return [(diagnostic.line, diagnostic.column, diagnostic.message) for diagnostic in lint_text(source) if diagnostic.rule == "structure/bold-label"]


@pytest.mark.parametrize(
    ("source", "environment"),
    [
        ("**Question.** What is $x$?\n", "question"),
        ("__Proof.__ Trivial.\n", "proof"),
        ("**Remark**: The map is open.\n", "remark"),
        ("**Main Theorem.** Every group acts.\n", "theorem"),
        ("**Definition 1.2 (Weyl).** A group.\n", "definition"),
        ("**Exercise**\n\nShow that $G$ is abelian.\n", "exercise"),
        ("> **Note.** Quoted.\n", "note"),
        ("::: {.example}\n**Warning.** Careful.\n:::\n", "warning"),
    ],
)
def test_bold_run_in_label_warns_with_environment(source: str, environment: str) -> None:
    findings = bold_label_findings(source)
    assert len(findings) == 1
    assert f"`::: {{.{environment}}}`" in findings[0][2]


@pytest.mark.parametrize(
    "source",
    [
        "Not **bold.** here.\n",
        "**Bold** words open this sentence.\n",
        "- **Item.** In a list.\n",
        "~~~markdown\n**Question.** Literal.\n~~~\n",
        "**A bold opening sentence that runs far past any label length limit at all.** Text.\n",
    ],
)
def test_bold_text_that_is_not_a_run_in_label_does_not_warn(source: str) -> None:
    assert bold_label_findings(source) == []


def test_bold_label_location_skips_earlier_unflagged_bold_paragraphs() -> None:
    source = "**Bold** words open this sentence.\n**wrapped** continuation line.\n\n# Section\n**Question.** What?\n"
    assert [finding[:2] for finding in bold_label_findings(source)] == [(5, 1)]


def test_bold_label_location_follows_lists_and_display_math() -> None:
    source = "- **Item.** In a list.\n**Lemma.** Lazy continuation.\n\n$$\nx\n$$\n\n**$G$-sets.** Defined here.\n\n  **Theorem.** Indented.\n"
    assert [finding[:2] for finding in bold_label_findings(source)] == [(8, 1), (10, 3)]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("**Note.** Text.\n", (1, 1, 1, 10)),
        (">\t**Note.** Text.\n", (1, 3, 1, 12)),
        ("> **Note.\n> More.** Text.\n", (1, 3, 2, 10)),
        ("  \r**Note.** Text.\n", (1, 4, 1, 13)),
        ("**Note.**\r\n", (1, 1, 1, 10)),
    ],
)
def test_bold_label_range_is_the_authored_strong_inline(source: str, expected: tuple[int, int, int, int]) -> None:
    (finding,) = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "structure/bold-label"]
    assert (finding.line, finding.column, finding.end_line, finding.end_column) == expected


def test_file_path_range_after_ignored_carriage_return() -> None:
    (finding,) = [diagnostic for diagnostic in lint_text("\r`a.md`\n") if diagnostic.rule == "link/file-path"]
    assert (finding.line, finding.column, finding.end_line, finding.end_column) == (1, 2, 1, 8)


def test_bold_label_without_environment_name_lists_choices() -> None:
    (finding,) = bold_label_findings("**Why care** about this?\n\nText.\n\n**Why care**\n")
    assert "`::: {.theorem}`, `::: {.definition}` or `::: {.remark}`" in finding[2]


def test_bold_numbered_section_title_suggests_heading() -> None:
    (finding,) = bold_label_findings("**1.4. Not the whole story.**\n")
    assert finding[2].endswith("Use a Markdown heading.")


def manual_numbering(source: str) -> list[tuple[int, str]]:
    return [(diagnostic.line, source.splitlines()[diagnostic.line - 1]) for diagnostic in lint_text(source) if diagnostic.rule == "numbering/manual"]


@pytest.mark.parametrize(
    "source",
    [
        "# 1 Introduction\n",
        "## 2.3. Picard groups\n",
        "## Chapter 4\n",
        "**Theorem 2.6.** Every group acts.\n",
        "**Proposition 1.1 (Weyl).** Text.\n",
        "*Lemma 3* Text.\n",
        "Definition 1.2. A group is a set.\n",
        "Exercise 4: Show it.\n",
        "> **Remark 5.** Quoted.\n",
        '::: {.theorem title="Theorem 3"}\nText.\n:::\n',
        "$$\nx = y \\tag{3.1}\n$$\n",
    ],
)
def test_hand_numbered_items_are_errors(source: str) -> None:
    (diagnostic,) = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "numbering/manual"]
    assert diagnostic.severity == "error"


@pytest.mark.parametrize(
    "source",
    [
        "# Introduction\n",
        "## 2021-05-06 Lecture\n",
        "::: {.theorem #thm:main}\nText.\n:::\n\nBy @thm:main.\n",
        "Theorem 2.6 of the book says so.\n",
        "By [@hartshorne, Theorem 2.6] it holds.\n",
        "$$\nx = y \\tag{*}\n$$\n",
        "~~~markdown\n**Theorem 2.6.** Literal.\n~~~\n",
        "1. First item.\n2. Second item.\n",
    ],
)
def test_unnumbered_items_and_external_references_pass(source: str) -> None:
    assert manual_numbering(source) == []


@pytest.mark.parametrize(
    ("opening", "start_column", "end_column"),
    [
        ("Theorem [2.](#a)", 1, 12),
        ("Theorem\\ 2.", 1, 12),
        ("**Theorem** [2.](#a)", 1, 16),
        ("**Theorem 2.", 1, 13),
    ],
)
def test_manual_numbering_locates_the_declaration_before_its_reference(opening: str, start_column: int, end_column: int) -> None:
    suffix = "**" if opening == "**Theorem 2." else ""
    source = opening + " Text mentions Theorem 2." + suffix + "\n"
    declaration, reference = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "numbering/manual"]
    assert "is numbered by hand" in declaration.message
    assert (declaration.line, declaration.column, declaration.end_line, declaration.end_column) == (1, start_column, 1, end_column)
    assert "cites a hand-numbered item" in reference.message
    assert reference.column == source.rindex("Theorem 2.") + 1


def test_references_to_hand_numbers_in_the_document_are_errors() -> None:
    source = (
        "## 2 Groups\n\n"
        "**Lemma 2.1.** Text.\n\n"
        "$$\nx \\tag{4}\n$$\n\n"
        "By Lemma 2.1, Equation (4) and § 2, but not Theorem 7.\n"
        "See [@book, Lemma 2.1] and Lemma 2.1 of [Man99].\n"
    )
    assert [line for line, _text in manual_numbering(source)] == [1, 3, 6, 9, 9, 9]


def test_references_match_hand_numbers_only_within_their_family() -> None:
    source = "**Theorem 2.** Text.\n\nSee Chapter 2 and equation (2) of the book.\n"
    assert [line for line, _text in manual_numbering(source)] == [1]


def test_nested_div_opener_without_space_before_attributes_is_located() -> None:
    source = "::::{.outer}\n\n:::{.inner}\nText.\n:::\n::::\n"
    (finding,) = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "structure/nested-fenced-div"]
    assert finding.line == 3


def test_heading_changed_by_smart_typography_is_located() -> None:
    source = "# Notes\n\n## Borel's theor-- \"fixed\" points...\n\n## Borel's theorem\n\n## Borel's theorem\n"
    (finding,) = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "heading/duplicate"]
    assert finding.line == 7


def test_sibling_fenced_divs_do_not_warn_as_nested() -> None:
    source = "::: {.first}\nOne.\n:::\n\n::: {.second}\nTwo.\n:::\n"
    assert "structure/nested-fenced-div" not in rule_ids(source)


def test_div_fence_lookalike_inside_code_does_not_affect_nested_div_reconciliation() -> None:
    source = ":::: {.outer}\n\n~~~markdown\n::: {.not-a-div}\n~~~\n\n::: {.inner}\nText.\n:::\n::::\n"
    findings = [diagnostic for diagnostic in lint_text(source) if diagnostic.rule == "structure/nested-fenced-div"]
    assert len(findings) == 1
    assert findings[0].line == 7


def test_nested_native_html_divs_are_not_fenced_div_diagnostics() -> None:
    source = "<div>\n<div>\nText.\n</div>\n</div>\n"
    assert "structure/nested-fenced-div" not in rule_ids(source)


def test_padded_link_text_is_valid_pandoc_link_not_malformed_syntax() -> None:
    assert "link/text-padding" not in rule_ids("[ text ](https://example.com)\n")


@pytest.mark.parametrize(
    "source",
    [
        "Inline $x_i with no closer.\n",
        "Inline \\(x_i with no closer.\n",
        "\\[\nx_i\n",
    ],
)
def test_unparsed_math_openers_are_not_reclassified_as_math_errors(source: str) -> None:
    assert not any(rule.startswith("math/unclosed-") for rule in rule_ids(source))


def test_math_code_and_raw_tex_are_opaque_to_markdown_rules() -> None:
    source = "Math $[x][missing] * text * x_i$, \\(y_j [bad](url]\\), and \\underline{z_k}.\n\n```text\n#Heading\n[text][missing]\nhttps://example.com\n```\n"
    diagnostics = lint_text(
        source,
        LintOptions(styles=frozenset({StyleRule.BARE_URL})),
    )
    assert diagnostics == []


def test_semantic_math_macros_and_braced_scripts_are_quiet() -> None:
    source = (
        r"$x_{i_j}, x_i^j, \Hom_R(M,N), \operatorname{Spec} R, \sin x$"
        "\n"
        r"\[ \mathrm{Hom}(M,N) \to \operatorname{Proj}(S) \]"
        "\n"
    )
    rules = rule_ids(source)
    assert "math/repeated-subscript" not in rules
    assert "math/repeated-superscript" not in rules
    assert "math/bare-operator" not in rules


def test_notation_policy_rules_stay_inside_math_regions() -> None:
    fenced = "```tex\n$A \\cap B \\subseteq C$\n```\n"
    rules = rule_ids(fenced)
    assert "math/subset-notation" not in rules
    assert "math/set-operation-notation" not in rules

    commented = "$$\nA \\cap B % \\subseteq C\n$$\n"
    rules = rule_ids(commented)
    assert "math/set-operation-notation" in rules
    assert "math/subset-notation" not in rules

    prose = "The subset $A \\injects B$ is a mono.\n"
    rules = rule_ids(prose)
    assert "math/subset-notation" not in rules
    assert "math/set-operation-notation" not in rules


def test_escaped_braces_and_tex_comments_do_not_corrupt_math_group_balance() -> None:
    source = "$\\left\\{ x_{i} \\right\\}$\n\n$$\nx_{i} % a comment with unmatched } and \\right\n+ y_{j}\n$$\n"
    rules = rule_ids(source)
    assert not any(
        rule
        in {
            "math/unclosed-group",
            "math/unmatched-group-close",
            "math/unclosed-left",
            "math/unmatched-right",
        }
        for rule in rules
    )


def test_tex_and_math_examples_inside_code_fences_are_literal() -> None:
    source = "```tex\n\\begin{align}\n$x_i_j = Hom(M,N)$\n\\end{equation}\n```\n"
    rules = rule_ids(source)
    assert "tex/mismatched-environment" not in rules
    assert "math/repeated-subscript" not in rules
    assert "math/bare-operator" not in rules


def test_valid_reference_footnote_fragment_and_image_are_quiet() -> None:
    source = (
        "# Target Heading\n\n[reference][ref] and [fragment](#target-heading) and ![diagram](image.png).\n\nText[^note].\n\n[ref]: https://example.com\n[^note]: Footnote.\n"
    )
    assert lint_text(source) == []


def test_local_file_and_cross_file_fragment_validation(tmp_path: Path) -> None:
    source_path = tmp_path / "source.md"
    target = tmp_path / "target.md"
    target.write_text("# Existing Heading\n")
    source = "[ok](target.md#existing-heading) [missing](absent.md) [bad-fragment](target.md#missing-heading)\n"
    rules = rule_ids(source, source_path=source_path)
    assert "link/missing-local-target" in rules
    assert "link/invalid-fragment" in rules


def test_opt_in_style_rules_are_not_default_policy() -> None:
    source = "* one\n+ two\n\n~~~python\nx=1\n~~~\n\n```python\ny=2\n```\n\nhttps://example.com\n\n## Heading.\n\n<span>html</span>\n"
    default_rules = rule_ids(source)
    assert not any(rule.startswith("style/") for rule in default_rules)

    options = LintOptions(
        styles=frozenset(
            {
                StyleRule.UNORDERED_LIST_MARKER,
                StyleRule.FENCE_MARKER,
                StyleRule.BARE_URL,
                StyleRule.HEADING_PUNCTUATION,
                StyleRule.REQUIRE_H1,
                StyleRule.NO_INLINE_HTML,
            }
        )
    )
    styled = rule_ids(source, options=options)
    assert {
        "style/unordered-list-marker",
        "style/fence-marker",
        "style/bare-url",
        "style/heading-punctuation",
        "style/required-h1",
        "style/no-inline-html",
    } <= styled


def test_line_length_is_an_explicit_policy_and_skips_code() -> None:
    source = "ordinary line that is definitely long\n\n```text\nthis code line is also definitely long\n```\n"
    diagnostics = lint_text(source, LintOptions(max_line_length=20))
    line_length = [d for d in diagnostics if d.rule == "style/line-length"]
    assert [d.line for d in line_length] == [1]


def test_reference_labels_are_case_and_whitespace_normalized() -> None:
    source = "[use][Some   Label]\n\n[some label]: /target\n"
    rules = rule_ids(source)
    assert "reference/undefined" not in rules
    assert "reference/unused-definition" not in rules


def test_duplicate_ids_inside_math_or_code_are_not_pandoc_attribute_ids() -> None:
    source = "$\\{#same\\}$\n\n```text\n{#same}\n{#same}\n```\n"
    assert "pandoc/duplicate-identifier" not in rule_ids(source)


def test_missing_pandoc_frontmatter_resources_are_path_aware(tmp_path: Path) -> None:
    source_path = tmp_path / "paper.md"
    (tmp_path / "refs.bib").write_text("@book{ok, title={OK}}\n")
    (tmp_path / "second.bib").write_text("@book{second, title={Second}}\n")
    source = (
        "---\n"
        "bibliography: [refs.bib, missing-inline.bib]\n"
        "include-in-header:\n"
        "  - second.bib\n"
        "  - headers/missing.tex\n"
        "csl: styles/missing.csl\n"
        "template: named-template\n"
        "---\n\n"
        "Text.\n"
    )
    diagnostics = lint_text(source, source_path=source_path)
    missing = [d for d in diagnostics if d.rule == "pandoc/missing-resource"]
    assert len(missing) == 3
    assert {d.data["resource"] for d in missing} == {
        "missing-inline.bib",
        "headers/missing.tex",
        "styles/missing.csl",
    }


MATH_IN_PROSE = (
    "Passage from bilinear form b: M⊗_R M→R on free M≅R^n to polynomial "
    "b(x,x)∈R[x_0..x_{n-1}]; Lambert series \\sum a_n q^n/(1-q^n) and "
    "Mobius inversion \\mu(n/d), graded \\[a_i\\].\n"
)


def _findings(source: str, rule: str) -> list[str]:
    return [source.splitlines()[d.line - 1][d.column - 1 : d.end_column - 1] for d in lint_text(source) if d.rule == rule and d.line == d.end_line]


def test_tex_notation_outside_math_mode_is_reported() -> None:
    """
    Outside `$...$`, `_` is an emphasis delimiter, and `\\sum` is raw TeX that pandoc drops
    from HTML output. Each site is named where it stands.
    """
    assert _findings(MATH_IN_PROSE, "math/outside-math-mode") == [
        "_R",
        "^n",
        "_0",
        "_{n-1}",
        "\\sum",
        "_n",
        "^n",
        "^n",
        "\\mu",
    ]


def test_unicode_math_symbols_outside_math_mode_are_reported() -> None:
    assert _findings(MATH_IN_PROSE, "math/unicode-symbol") == ["⊗", "→", "≅", "∈"]


def test_code_spans_are_those_pandoc_reads() -> None:
    """
    A code span cannot cross a blank line, so a stray backtick in one paragraph
    leaves the next paragraph's code span alone. Inside a pipe table Pandoc pairs
    the stray backtick with the next one, across the cell bars, and `x_0` in the
    following row is prose.
    """
    assert "math/outside-math-mode" not in rule_ids("A stray ` backtick.\n\nThen `x_0 in R^n` in code.\n")
    table = "| a | b |\n| --- | --- |\n| stray ` | y |\n| `x_0` | `R^n` |\n"
    assert _findings(table, "math/outside-math-mode") == ["_0", "^n"]


def test_math_between_a_heading_attribute_and_an_escaped_hash_is_math() -> None:
    """`{#sec-t}` and `^{\\#}` are Pandoc syntax, not the ends of one Jinja comment."""
    source = "# T {#sec-t}\n\nA $\\mathcal B_{R,R}$ x.\n\nB $H^{\\#}=H$ y.\n"
    assert "math/outside-math-mode" not in rule_ids(source)


def test_tex_in_a_div_title_is_not_prose() -> None:
    source = '::: {.theorem title="The Witt ring of $\\mathbb Z$"}\nText.\n:::\n'
    assert "math/outside-math-mode" not in rule_ids(source)


def test_a_tex_command_with_options_is_not_prose() -> None:
    """Pandoc reads `\\hyperref[key]{text}` as raw TeX, like `\\cref{key}`."""
    source = "See \\hyperref[thm:x_1]{the theorem} and \\cite[p. 2]{knuth}, then x_0.\n"
    assert _findings(source, "math/outside-math-mode") == ["_0"]


def test_footnote_labels_are_not_prose() -> None:
    """
    `[^label]` is Pandoc's footnote syntax: the marker of a reference and the
    label of its definition, in any form of label and wherever the definition
    stands. The prose of the document and of each note body is still judged.
    """
    source = (
        "# Fibers\n\n"
        "By the theorem the fibers are known.[^1] See below.[^note-x] Also x^2 "
        "here.[^note_1] Quoted.[^\\alpha] Empty.[^e_1] Inline.^[With y_0 inside.]\n\n"
        "[^1]: The degenerate fibers are listed.\n\n"
        "[^note-x]: A first paragraph.\n\n"
        "    A second paragraph with R^n in it.\n\n"
        "[^note_1]:\n"
        "    A body on the next line.\n\n"
        "> [^\\alpha]: In a quote.\n\n"
        "[^e_1]:\n"
    )
    assert _findings(source, "math/outside-math-mode") == ["^2", "_0", "^n"]


def test_unicode_in_a_footnote_label_is_not_reported() -> None:
    """No output shows a footnote label; the note's prose is still judged."""
    source = "Five.[^α] Text with ⊗ here.\n\n[^α]: Body with → in it.\n"
    assert _findings(source, "math/unicode-symbol") == ["⊗", "→"]


def test_unicode_math_symbols_in_math_and_untyped_fences() -> None:
    """Math and unnamed fences retain diagnostics; literal spans and named fences do not."""
    source = "Code `x ∈ M`, math $α$.\n\n```\nψ_p(∇): T → End(E)\n```\n\n```lean\ntheorem t : ∀ n : ℕ, n = n := fun _ => rfl\n```\n"
    assert _findings(source, "math/unicode-symbol") == ["α", "ψ", "∇", "→"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<!-- F₂d and Γ₂d -->\n", []),
        ("Example `AltBil⊆SkewBil` and `γ`.\n", []),
        (
            "γ <!-- γ --> `γ` **γ** [γ](https://example.org/)\n",
            [(1, 1), (1, 20), (1, 25)],
        ),
        ("``γ ` δ`` γ\n", [(1, 11)]),
        ("A `γ\nδ` γ\n", [(2, 4)]),
        ("γ <!--\nγ\n--> γ\n", [(1, 1), (3, 5)]),
        ("<!-- γ --> γ\n", [(1, 12)]),
        ("> <!-- γ\n> δ -->\n> γ\n", [(3, 3)]),
        ("| A | B |\n| --- | --- |\n| `γ` | γ |\n", [(3, 9)]),
        ("A[^n].\n\n[^n]: `γ` δ <!-- α -->\n", [(3, 11)]),
        ("A `γ` and `δ\n\nγ\n", [(1, 12), (3, 1)]),
        ("A \\<!-- γ --> and \\`δ\\`.\n", [(1, 9), (1, 21)]),
        ('<span title="γ">δ</span>\n', [(1, 14), (1, 17)]),
        ("A\t`γ`\tδ\n", [(1, 7)]),
        ("γ x^`γ`^ γ\n", [(1, 1), (1, 10)]),
        ("γ x~`γ`~ γ\n", [(1, 1), (1, 10)]),
        ("x^γ`β`α^\n", [(1, 3), (1, 7)]),
        ("x~γ``β`δ``α~\n", [(1, 3), (1, 11)]),
        ("x^γ\\`β\\`α^\n", [(1, 3), (1, 9)]),
        ("x^γ`β&amp;δ`α^\n", [(1, 3), (1, 13)]),
    ],
)
def test_unicode_math_symbols_exclude_parsed_comments_and_code_spans(source: str, expected: list[tuple[int, int]]) -> None:
    """Use real Pandoc syntax, not a textual delimiter heuristic; retain source positions."""
    diagnostics = [d for d in lint_text(source) if d.rule == "math/unicode-symbol"]
    assert [(d.line, d.column) for d in diagnostics] == expected
    for diagnostic in diagnostics:
        assert diagnostic.end_line == diagnostic.line
        assert diagnostic.end_column == diagnostic.column + 1


def test_headings_with_inline_math_or_code_are_still_headings() -> None:
    """
    A heading that contains `$...$` or a code span is a heading: its explicit and
    automatic identifiers resolve fragments, and it counts for duplicates.
    """
    source = (
        "## Plain $x\\to y$ heading {#custom-id}\n\n"
        "## The `run_all` command\n\n"
        "## Sets $A_i \\otimes B$ and $\\pi_1$\n\n"
        "[x](#custom-id), [y](#the-run_all-command), "
        "[z](#sets-a_i-otimes-b-and-pi_1)\n\n"
        "## The `run_all` command\n"
    )
    rules = rule_ids(source)
    assert "link/invalid-fragment" not in rules
    assert "heading/duplicate" in rules


def test_intraword_underscores_stay_in_heading_identifiers() -> None:
    """Pandoc's `intraword_underscores` keeps `is_simple`'s `_` as text, and in the id."""
    source = "## The is_simple check\n\n[a](#the-is_simple-check)\n"
    assert "link/invalid-fragment" not in rule_ids(source)


def test_a_fragment_after_bracketed_link_text_is_not_prose() -> None:
    """Link text holding `$R[[t]]$` still ends in a destination, not prose."""
    source = "## Operators on $R[[t]]$ and $\\partial_t$\n\n"
    source += "- [Operators on $R[[t]]$](#operators-on-rt-and-partial_t)\n"
    assert "math/outside-math-mode" not in rule_ids(source)


def test_escaped_list_markers_are_not_math_delimiters() -> None:
    """Flowmark writes `1\\)`, `A\\)` and `\\(1)` so a wrapped line is not a list."""
    source = "- Bounds (Thms. 3.4, App.\n  A\\) give enclosures, step\n  \\(1) holds.\n"
    assert "math/backslash-delimiter" not in rule_ids(source)


def test_math_notation_rules_are_quiet_on_prose_code_math_and_urls() -> None:
    source = (
        "Prose with an em dash — and is_simple, __init__, snake_case_name.\n\n"
        "Pandoc sub/superscript: H~2~O and x^2^. Emphasis: _word_ and *word*.\n\n"
        "Math $M \\otimes_R M \\to R$, $x_{n-1}$, and code `x_0 in R^n`.\n\n"
        "See https://example.com/a_b/x_1 and [doc](notes/file_1.md).\n"
    )
    rules = rule_ids(source)
    assert "math/outside-math-mode" not in rules
    assert "math/unicode-symbol" not in rules


def rule_lines(source: str, rule: str, severity: str = "error") -> list[int]:
    return [diagnostic.line for diagnostic in lint_text(source) if diagnostic.rule == rule and diagnostic.severity == severity]


def test_yaml_keys_after_the_front_matter_are_errors() -> None:
    source = (
        "---\ntitle: Candidates\ntags:\n  - coble\n---\n"
        "notes: |-\n  Provenance: a notebook.\n\n"
        "# Candidates\n\n"
        "status: partial\nunit: computation\n\n"
        "::: {.remark}\naliases:\n  - other\n:::\n"
    )
    assert rule_lines(source, "structure/yaml-in-body") == [6, 11, 15]


def test_unclosed_front_matter_is_yaml_in_body() -> None:
    assert rule_lines("---\ntitle: A\n", "structure/yaml-in-body") == [2]


@pytest.mark.parametrize(
    "source",
    [
        "---\nnotes: |-\n  Text.\n---\n\nBody.\n",
        "Note: this is prose.\n",
        "Here are the keys:\n\n- one\n",
        "```yaml\nnotes: |-\n  Text.\n```\n",
        "- item: value\n",
        "See https://example.com for more.\n",
    ],
)
def test_prose_and_literal_yaml_are_not_yaml_in_body(source: str) -> None:
    assert rule_lines(source, "structure/yaml-in-body") == []


def test_file_paths_in_inline_code_are_reported() -> None:
    source = (
        "Provenance: `/home/user/notebooks/Coble Lattice Invariants.ipynb` and\n"
        "`.../sage-scripts/init.sage`.\n\n"
        "`content_pandoc/sections/Open_Problems/Open_Problems.md` records it.\n\n"
        "See `~/notes/x.md`, `../draft.tex` and `README.md`.\n"
    )
    assert rule_lines(source, "link/file-path", "warning") == [1, 2, 4, 6, 6, 6]


@pytest.mark.parametrize(
    "source",
    [
        "Call `np.array` on `x/y`.\n",
        "The `and/or` case and `https://example.com/a.md`.\n",
        "[`notes/a.md`](notes/a.md) is a link.\n",
        "```sh\ncat /home/user/a.md\n```\n",
        "Run `lem:divisibilityTcoOne` and `1/2`.\n",
    ],
)
def test_code_that_is_not_a_file_path_passes(source: str) -> None:
    assert rule_lines(source, "link/file-path", "warning") == []


def test_table_rows_wider_than_the_header_are_errors() -> None:
    source = "| Note | Link |\n| --- | --- |\n| a | [[target|label]] |\n| b | [[target\\|label]] |\n| c |\n"
    assert rule_lines(source, "table/dropped-cells") == [3]


def test_cross_reference_ids_without_at_are_errors() -> None:
    source = "The proof of `lem:divisibilityTcoOne` assumes uniqueness.\n\nBy lem:divisibilityTcoOne and (thm:main), see `eq:quadratic-form`.\n"
    assert rule_lines(source, "link/reference-format") == [1, 3, 3, 3]


@pytest.mark.parametrize(
    "source",
    [
        "By @lem:divisibilityTcoOne and [@thm:main; @eq:a].\n",
        "::: {.lemma #lem:divisibilityTcoOne}\nText.\n:::\n",
        "## Heading {#sec:intro}\n\nSee [the lemma](#lem:a) and [[note#lem:a]].\n",
        "See https://example.com/sec:a and `x:y`.\n",
        "```md\nSee lem:a.\n```\n",
        "An example: eq: is a key, and Note:this is prose.\n",
    ],
)
def test_cited_ids_and_lookalikes_are_not_reference_format_errors(
    source: str,
) -> None:
    assert rule_lines(source, "link/reference-format") == []


@pytest.mark.parametrize(
    ("rule", "source", "expected_lines"),
    [
        ("code/missing-language", "    different\n\n~~~\nsame\n~~~\n", [3]),
        ("heading/duplicate", "> ## Same\n\n## Same\n", [3]),
        ("math/outside-math-mode", "`\\begin{align}`\n\nUse \\sum here.\n\n`\\end{align}`\n", [3]),
        ("structure/bold-label", "- **Theorem.** List item.\n\n**Theorem.** Text.\n", [3]),
        ("numbering/manual", "    Theorem 2. Literal\n\n**Theorem 2.** Text.\n", [3]),
        ("structure/yaml-in-body", "    title: Literal\n\ntitle: Authored\n", [3]),
        ("link/file-path", "[`a.md`](a.md)\n\n`a.md`\n", [3]),
        ("link/reference-format", "[`thm:main`](#thm:main)\n\n`thm:main`\n", [3]),
        ("link/reference-format", "[thm:main](#thm:main)\n\nthm:main\n", [3]),
        ("code/missing-language", "> ~~~\n> code\n> ~~~\n", [1]),
    ],
)
def test_sourcepos_locates_only_the_authored_construct(rule: str, source: str, expected_lines: list[int]) -> None:
    assert [d.line for d in lint_text(source) if d.rule == rule] == expected_lines


@pytest.mark.parametrize(
    ("rule", "source", "expected_lines"),
    [
        ("link/file-path", "Para\u2028some\n\n`a.md`\n", [3]),
        ("code/missing-language", "Para\u2028some\n\n~~~\ncode\n~~~\n", [3]),
        ("heading/duplicate", "Para\u2028some\n\n## H\n\n## H\n", [5]),
    ],
)
def test_sourcepos_uses_pandoc_line_boundaries(rule: str, source: str, expected_lines: list[int]) -> None:
    assert [diagnostic.line for diagnostic in lint_text(source) if diagnostic.rule == rule] == expected_lines


@pytest.mark.parametrize(
    "source",
    [
        "> ~~~\n> code\n> ~~~\n> after\n",
        "> > ~~~\n> > code\n> > ~~~\n> > after\n",
    ],
)
def test_positioned_fence_before_quoted_prose(source: str) -> None:
    (finding,) = [d for d in lint_text(source) if d.rule == "code/missing-language"]
    assert (finding.line, finding.column) == (1, source.index("~~~") + 1)


def test_positioned_div_with_ignored_carriage_return() -> None:
    source = "::: {.outer}\n\n:::\r {.inner}\n## H\n:::\n:::\n"
    (finding,) = [d for d in lint_text(source) if d.rule == "structure/nested-fenced-div"]
    assert (finding.line, finding.column) == (3, 1)


@pytest.mark.parametrize(
    ("source", "rule", "positions"),
    [
        ("~\r~~\ncode\n~\r~~\n", "code/missing-language", [(1, 1)]),
        ("~~~\ncode\n~\r~~\n", "code/missing-language", [(1, 1)]),
        ("~~~{=tex}\n$\\sum_i x_i$\n~~~\n", "math/outside-math-mode", []),
        (
            'Theorem 2. X\n\nSee [Theorem 2](<Theorem 2> "Theorem 2") and Theorem 2.\n',
            "numbering/manual",
            [(1, 1), (3, 6), (3, 46)],
        ),
    ],
)
def test_positioned_construct_syntax_and_metadata(source: str, rule: str, positions: list[tuple[int, int]]) -> None:
    assert [(d.line, d.column) for d in lint_text(source) if d.rule == rule] == positions


@pytest.mark.parametrize("identifier", ["thm:main", "thm\r:main", "thm:\rmain", "thm:ma\rin"])
def test_reference_format_ignores_carriage_returns_with_exact_span(identifier: str) -> None:
    source = f"See {identifier}.\n"
    (finding,) = [d for d in lint_text(source) if d.rule == "link/reference-format"]
    assert (finding.line, finding.column, finding.end_line, finding.end_column) == (1, 5, 1, source.index(".") + 1)


def test_missing_link_target_is_reported_at_the_link_and_not_at_equal_text_before_it() -> None:
    text = "First come the notes and (notes.md), only as words.\n\nSee [the notes](notes.md).\n"
    found = [item for item in lint_text(text, source_path=Path("/nowhere/page.md")) if item.rule == "link/missing-local-target"]
    assert [(item.line, item.column) for item in found] == [(3, 6)]


def test_repeated_blocks_each_keep_their_own_finding() -> None:
    text = "\n\n".join(["See [the notes](notes.md)."] * 3) + "\n"
    found = [item for item in lint_text(text, source_path=Path("/nowhere/page.md")) if item.rule == "link/missing-local-target"]
    assert [item.line for item in found] == [1, 3, 5]
