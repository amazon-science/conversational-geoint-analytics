"""Prose docs must not carry bare ``#NN`` issue or ``!NN`` merge-request refs.

GitLab renders ``#NN`` in any Markdown file as a link to issue NN (and ``!NN``
to merge request NN) *of the project the file is viewed in*. A reference
written against one tracker therefore points at an unrelated issue when the
same file is read from a fork or a mirror, and nothing about the link says it
is wrong. A reference must name its project (``group/project#NN``, which GitLab
resolves to that project from anywhere) or not be a reference at all; ``#NN``
that is not an issue (a ranking, a story number) must not look like one.

Fenced code blocks, inline code spans and HTML comments are not linked by GitLab
and are not checked.

Run with:
    uv run pytest packages/tests/docs/test_bare_issue_refs.py -v
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

#: Prose documentation: the published docs tree, and the docs and READMEs that
#: live beside the source. Agent instruction files (AGENTS.md, SKILL.md,
#: .agents/) are out of scope: their ``#NN`` are usage examples for
#: the tracker the agent is working in.
DOC_PATHSPECS = (
    "docs/*.md",
    "src/*/docs/*.md",
    "src/*README.md",
    "packages/*README.md",
    "README.md",
    "CHANGELOG*.md",
)

#: ``#NN`` (issue) or ``!NN`` (merge request) that GitLab would turn into a
#: link: not preceded by a word character (``group/project#12`` is qualified,
#: ``page#12`` is an anchor), ``&`` (``&#123;`` is an entity) or another sigil.
_BARE_REF = re.compile(r"(?<![\w&#!/])[#!]\d+(?![\w-])")
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_CODE_SPAN = re.compile(r"(`+)(?:(?!\1).)+?\1")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def _doc_files() -> list[Path]:
    listed = subprocess.run(  # nosec B607
        ["git", "ls-files", "--", *DOC_PATHSPECS],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=True,
    ).stdout.split()
    return [REPO_ROOT / name for name in listed if "/node_modules/" not in name]


def bare_refs(markdown: str) -> list[tuple[int, str]]:
    """``(line number, reference)`` for every bare ``#NN`` outside code."""
    markdown = _HTML_COMMENT.sub(lambda m: "\n" * m.group().count("\n"), markdown)
    hits: list[tuple[int, str]] = []
    fence: str | None = None
    for number, line in enumerate(markdown.splitlines(), 1):
        opener = _FENCE.match(line)
        if fence is not None:
            if (
                opener
                and opener.group(1)[0] == fence[0]
                and len(opener.group(1)) >= len(fence)
            ):
                fence = None
            continue
        if opener:
            fence = opener.group(1)
            continue
        prose = _CODE_SPAN.sub("", line)
        hits.extend((number, ref) for ref in _BARE_REF.findall(prose))
    return hits


class TestScanner:
    @pytest.mark.parametrize(
        "markdown",
        [
            "Fixed in #717.",
            "See (#12) and #3",
            "the #1 failure",
            "User Story #5. An analyst",
            "Merged in !245.",
            "### Phase 1 (#137)",
        ],
    )
    def test_flags_a_bare_reference(self, markdown: str):
        assert bare_refs(markdown)

    @pytest.mark.parametrize(
        "markdown",
        [
            "Fixed in group/project#717.",
            "Inline `#717` code",
            "```\n#717\n```",
            "~~~mermaid\nstyle a fill:#000\n~~~",
            "<!-- #717 -->",
            "[anchor](page.md#12) and &#123;",
            "## Heading",
            "fill:#FED7AA",
            "Merged in group/project!245, see ![diagram](a.png)",
            "### Phase 1 (`#137`)",
        ],
    )
    def test_ignores_what_gitlab_does_not_link(self, markdown: str):
        assert bare_refs(markdown) == []


def test_docs_carry_no_bare_issue_refs():
    offenders = [
        f"{path.relative_to(REPO_ROOT)}:{number}: {ref}"
        for path in _doc_files()
        for number, ref in bare_refs(path.read_text())
    ]
    assert not offenders, (
        "bare #NN / !NN links to whichever project renders the file; qualify "
        "it as group/project#NN (in a heading, wrap it in backticks so the "
        "anchor is unchanged) or reword it:\n" + "\n".join(offenders)
    )
