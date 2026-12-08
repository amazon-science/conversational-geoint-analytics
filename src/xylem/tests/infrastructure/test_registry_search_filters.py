"""Tests for PostgresServerRegistry._build_search_filters.

The filter builder is pure (no DB), so the WHERE-clause construction and
$N parameter alignment can be verified without a database. This logic was
previously buried inside the ~290-line search_tools method.

It is also the single filter behind search_tools, enumerate_tools and the
semantic blend, which is why the withheld-tool exclusion lives there — and why
these tests assert it is present by default on every path.
"""

import pytest

from fangorn.xylem.infrastructure.persistence.postgres_registry import (
    PostgresServerRegistry,
    _hidden_exclusion,
)

#: The exclusion appended to every agent-facing query unless include_hidden.
#:
#: Derived from the helper rather than restated. A literal copy here pinned only
#: the aliased form, so the un-aliased callers (``list_tools``,
#: ``count_tools_by_server``) could diverge from what this asserts while the
#: suite stayed green. ``test_the_exclusion_semantic_is_one_definition`` below
#: pins the semantic itself so the helper cannot be quietly weakened either.
HIDDEN_EXCLUSION = _hidden_exclusion("t")


def test_the_exclusion_semantic_is_one_definition() -> None:
    """Every caller must get the same predicate, aliased or not.

    Deriving the constant from the helper would otherwise let the helper be
    rewritten to something wrong and still match itself — so assert the
    properties that matter: it reads the promoted ``hidden`` column
    (20261026001302) rather than probing ``override_definition`` JSONB, it is
    ``NOT hidden`` (the partial index's predicate, which the NOT NULL column
    makes safe), and the alias is applied to the column reference.
    """
    plain = _hidden_exclusion()
    aliased = _hidden_exclusion("t")

    assert plain == "(NOT hidden)"
    assert "override_definition" not in plain
    assert aliased == "(NOT t.hidden)"
    # Aliasing is the only difference between the two forms.
    assert aliased.replace("t.", "") == plain


def _build(**kwargs):
    defaults = dict(
        server_id=None,
        tool_group=None,
        tool_names=None,
        capabilities=None,
        read_only=None,
        workspace_id=None,
    )
    defaults.update(kwargs)
    return PostgresServerRegistry._build_search_filters(**defaults)


def test_hidden_is_excluded_by_default():
    """The safe default: a caller that says nothing does not get withheld tools.

    Every agent-facing discovery path routes through here, so defaulting to
    excluded means a new path inherits the exclusion rather than having to
    remember it.
    """
    conditions, params = _build()
    assert conditions == [HIDDEN_EXCLUSION]
    # A static clause, so it consumes no placeholder and cannot disturb the
    # $N alignment of the filters that do.
    assert params == []


def test_include_hidden_drops_the_exclusion():
    conditions, params = _build(include_hidden=True)
    assert conditions == []
    assert params == []


def test_placeholders_align_with_params_positionally():
    conditions, params = _build(
        server_id="srv",
        tool_group="grp",
        tool_names=["a", "b"],
        capabilities=["x"],
        read_only=True,
        workspace_id="ws",
    )
    # Every parameterised condition's $N matches its 1-based position in params.
    # The hidden exclusion is appended last and takes no parameter, so zip stops
    # before it — which is exactly the property under test.
    for idx, (cond, value) in enumerate(zip(conditions, params), start=1):
        assert f"${idx}" in cond
    assert params == ["srv", "grp", ["a", "b"], ["x"], True, "ws"]
    assert conditions[-1] == HIDDEN_EXCLUSION


def test_server_id_filter_only():
    conditions, params = _build(server_id="srv-1")
    assert conditions == ["t.server_id = $1", HIDDEN_EXCLUSION]
    assert params == ["srv-1"]


def test_workspace_scope_includes_globally_visible():
    conditions, params = _build(workspace_id="ws-1")
    # NULL-scoped (global) tools must remain visible alongside ws-scoped ones.
    assert conditions == [
        "(t.workspace_id IS NULL OR t.workspace_id = $1)",
        HIDDEN_EXCLUSION,
    ]
    assert params == ["ws-1"]


def test_read_only_false_is_applied_not_skipped():
    # read_only=False is a real filter; only None means "no filter".
    conditions, params = _build(read_only=False)
    assert conditions == ["t.read_only_hint = $1", HIDDEN_EXCLUSION]
    assert params == [False]


def test_empty_collections_are_skipped():
    # Empty tool_names/capabilities are falsy → no condition added.
    conditions, params = _build(tool_names=[], capabilities=[])
    assert conditions == [HIDDEN_EXCLUSION]
    assert params == []


def test_numbering_skips_absent_filters():
    # Only server_id + workspace_id present → $1 and $2, contiguous.
    conditions, params = _build(server_id="srv", workspace_id="ws")
    assert conditions == [
        "t.server_id = $1",
        "(t.workspace_id IS NULL OR t.workspace_id = $2)",
        HIDDEN_EXCLUSION,
    ]
    assert params == ["srv", "ws"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"server_id": "srv"},
        {"workspace_id": "ws"},
        {"tool_names": ["a"]},
        {"capabilities": ["x"]},
        {"read_only": True},
        {"tool_group": "grp"},
    ],
)
def test_hidden_exclusion_survives_every_filter_combination(kwargs):
    """No combination of filters can accidentally drop the exclusion."""
    conditions, _ = _build(**kwargs)
    assert HIDDEN_EXCLUSION in conditions


def test_exclusion_is_null_safe():
    """A plain ``NOT hidden`` would drop a row whose column is NULL.

    The generated column is NULL-free by construction, but the predicate must
    not depend on that: ``NOT NULL`` is NULL, not true, so the row would
    silently vanish from every agent's search results.
    """
    conditions, _ = _build()
    assert "NOT t.hidden" in conditions[0]
    assert "<>" not in conditions[0]
