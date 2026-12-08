"""Unit tests for agent-authored document validation (stdlib, no lxml)."""

from __future__ import annotations

from fangorn.heartwood.document_validation import (
    DocumentValidation,
    normalize_and_validate,
    strip_enclosing_fence,
    validate_document,
)


class TestEmptyContent:
    def test_blank_html_is_error(self):
        r = validate_document("   \n  ", "html")
        assert r.ok is False
        assert any("empty" in e.lower() for e in r.errors)

    def test_blank_markdown_is_error(self):
        assert validate_document("", "markdown").ok is False


class TestHtmlLenient:
    def test_well_formed_html_valid_no_warnings(self):
        r = validate_document(
            "<!DOCTYPE html><html><body><h1>Hi</h1></body></html>", "html"
        )
        assert r.ok is True
        assert r.errors == []

    def test_fragment_valid(self):
        assert validate_document("<div><p>x</p></div>", "html").ok is True

    def test_unclosed_tag_is_warning_not_error(self):
        # A tag left open at document end (no ancestor close absorbs it) — a
        # browser still renders it, so we warn but never block.
        r = validate_document("<html><body><div><p>oops", "html")
        assert r.ok is True
        assert r.warnings

    def test_stray_closing_tag_is_warning(self):
        r = validate_document("<html><body>x</span></body></html>", "html")
        assert r.ok is True
        assert any("stray" in w for w in r.warnings)

    def test_void_element_not_flagged(self):
        # <br>/<img> never need closing — must not report as unclosed.
        r = validate_document("<html><body>x<br>y<img src='a'></body></html>", "html")
        assert r.ok is True
        assert not any("br" in w or "img" in w for w in r.warnings)

    def test_leading_code_fence_is_error(self):
        fenced = "```html\n<html><body>hi</body></html>\n```"
        r = validate_document(fenced, "html")
        assert r.ok is False
        assert any("fence" in e.lower() for e in r.errors)


class TestSvgStrict:
    def test_well_formed_svg_valid(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>'
        assert validate_document(svg, "svg").ok is True

    def test_unclosed_svg_is_error(self):
        r = validate_document('<svg><rect width="10"></svg>', "svg")
        assert r.ok is False
        assert r.errors

    def test_mismatched_tags_is_error(self):
        assert validate_document("<svg><g></svg>", "svg").ok is False

    def test_doctype_is_rejected(self):
        # Billion-laughs / XXE vector: a DOCTYPE in agent-authored SVG is refused
        # before the Expat parser ever sees it.
        svg = (
            '<!DOCTYPE svg [<!ENTITY x "boom">]>'
            '<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'
        )
        r = validate_document(svg, "svg")
        assert r.ok is False
        assert any("doctype" in e.lower() or "entity" in e.lower() for e in r.errors)

    def test_billion_laughs_entities_rejected(self):
        svg = (
            '<!DOCTYPE lolz [<!ENTITY lol "lol">'
            '<!ENTITY lol2 "&lol;&lol;&lol;">]>'
            "<svg>&lol2;</svg>"
        )
        r = validate_document(svg, "svg")
        assert r.ok is False
        assert r.errors

    def test_plain_svg_without_doctype_still_valid(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg"><circle r="5"/></svg>'
        assert validate_document(svg, "svg").ok is True


class TestSizeLimit:
    def test_oversize_content_is_error(self):
        from fangorn.heartwood.document_validation import MAX_ARTIFACT_BYTES

        big = "<html><body>" + ("x" * (MAX_ARTIFACT_BYTES + 1)) + "</body></html>"
        r = validate_document(big, "html")
        assert r.ok is False
        assert any("limit" in e.lower() or "mib" in e.lower() for e in r.errors)

    def test_size_guard_applies_to_all_types(self):
        from fangorn.heartwood.document_validation import MAX_ARTIFACT_BYTES

        big = "x" * (MAX_ARTIFACT_BYTES + 1)
        assert validate_document(big, "code").ok is False
        assert validate_document(big, "markdown").ok is False

    def test_normal_sized_content_passes(self):
        assert validate_document("<html><body>ok</body></html>", "html").ok is True


class TestNoGrammarTypes:
    def test_markdown_valid_when_nonempty(self):
        r = validate_document("# Title\n\nSome **text**.", "markdown")
        assert r.ok is True
        assert r.warnings == []

    def test_code_valid_when_nonempty(self):
        assert validate_document("def f():\n    return 1", "code").ok is True

    def test_stray_fence_in_markdown_is_fine(self):
        # A ``` inside markdown is content, not a structural error.
        assert validate_document("text ``` more", "markdown").ok is True


class TestSummary:
    def test_summary_states(self):
        assert DocumentValidation(ok=True).summary() == "valid"
        assert "1 error" in DocumentValidation(ok=False, errors=["x"]).summary()
        assert "1 warning" in DocumentValidation(ok=True, warnings=["w"]).summary()


class TestStripEnclosingFence:
    """The type-dependent fence heuristic (ported from the deleted
    roots-platform-artifacts ``TestGenerateFenceStripping`` when this logic moved to
    heartwood). Only an OUTERMOST fence is wrapper noise; interior fences are
    content and must survive.
    """

    def test_no_leading_fence_unchanged(self):
        assert strip_enclosing_fence("<h1>Hi</h1>", "html") == "<h1>Hi</h1>"

    def test_html_enclosing_fence_stripped(self):
        assert (
            strip_enclosing_fence("```html\n<h1>Hi</h1>\n```", "html") == "<h1>Hi</h1>"
        )

    def test_bare_enclosing_fence_stripped(self):
        assert strip_enclosing_fence("```\n<svg></svg>\n```", "svg") == "<svg></svg>"

    def test_missing_closing_fence_unchanged(self):
        # A leading fence with no bare closing fence is not a wrapper.
        text = "```html\n<h1>Hi</h1>"
        assert strip_enclosing_fence(text, "html") == text

    def test_interior_fences_preserved(self):
        # Only the outermost wrapper is removed; a fenced block inside survives.
        wrapped = "```markdown\n# Report\n```python\nx = 1\n```\n```"
        assert (
            strip_enclosing_fence(wrapped, "markdown")
            == "# Report\n```python\nx = 1\n```"
        )

    def test_markdown_real_code_block_not_stripped(self):
        # For markdown, a leading ```python is a REAL opening code block, not a
        # wrapper — even if a bare fence happens to close the document.
        text = "```python\nprint(1)\n```"
        assert strip_enclosing_fence(text, "markdown") == text

    def test_markdown_tagged_fence_is_stripped(self):
        # A markdown/md-tagged enclosing fence IS wrapper noise.
        assert (
            strip_enclosing_fence("```markdown\n# Title\n```", "markdown") == "# Title"
        )


class TestNormalizeAndValidate:
    """The single strip-then-validate path SaveArtifact runs on write — content
    is normalized (fence stripped) then validated in one pass before persist.
    """

    def test_strips_then_validates_returns_persisted_content(self):
        cleaned, result = normalize_and_validate("```html\n<h1>Hi</h1>\n```", "html")
        assert cleaned == "<h1>Hi</h1>"
        assert result.ok is True

    def test_fenced_and_unfenced_agree(self):
        # The invariant Gandalf's test_same_result_for_fenced_and_unfenced locks:
        # identical cleaned content and ok for wrapped vs raw input.
        fenced_clean, fenced = normalize_and_validate(
            "```html\n<h1>Hi</h1>\n```", "html"
        )
        raw_clean, raw = normalize_and_validate("<h1>Hi</h1>", "html")
        assert fenced_clean == raw_clean
        assert fenced.ok == raw.ok is True
