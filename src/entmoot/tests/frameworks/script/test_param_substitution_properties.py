"""Property-based attacks on the ``$params`` placeholder tokenizer.

The example-based suite next door pins the cases we already know about. These
tests attack the INVARIANTS instead, because the bugs this mechanism actually
produced were all "some input shape nobody thought to write an example for":

* a ``$params`` mention inside a COMMENT used to brick the whole script (the
  original line-based skip), which is what motivated tokenizing;
* a partially-substituted body is not a wrong answer — it is a ``NameError`` at
  run time, or worse a ``SyntaxError``, so the agent sees a dead end rather than
  a bad number.

Every property below is one an agent-authored script depends on for the run to
happen at all, so a counterexample is a real defect, not a style nit. Hypothesis
generates the shapes (nesting, adjacency, quoting) that hand-written examples
systematically miss.
"""

from __future__ import annotations

import ast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fangorn.entmoot.domain.script_parameters import (
    referenced_parameter_names,
    substitute_parameters,
)

# Valid Python identifiers — the only thing that can follow ``$params.``.
_NAMES = st.from_regex(r"\A[a-z][a-z0-9_]{0,12}\Z", fullmatch=True)

# Values a parameter can legally carry. Substitution emits ``params['name']``,
# so the value only has to survive being passed through the params mapping.
_VALUES = st.one_of(
    st.integers(min_value=-(10**6), max_value=10**6),
    st.floats(allow_nan=False, allow_infinity=False, width=32),
    st.text(max_size=40),
    st.booleans(),
    st.none(),
    st.lists(st.integers(), max_size=5),
)

# Text that must never be treated as a placeholder, however it is arranged.
_INERT = st.sampled_from([
    "cost = 5",
    "label = 'total'",
    "print('done')",
    "n = len(rows)",
    "flag = True",
])


class TestSubstitutionAlwaysYieldsParsablePython:
    """A substituted body must still parse — a SyntaxError is a dead end."""

    @given(name=_NAMES, value=_VALUES)
    @settings(max_examples=150, deadline=None)
    def test_executable_placeholder_substitutes_to_valid_python(self, name, value):
        code = f"x = $params.{name}\nx"
        out = substitute_parameters(code, {name: value})
        # Parses, and the placeholder is fully gone (a leftover ``$`` would be a
        # SyntaxError the agent cannot act on).
        ast.parse(out)
        assert "$params" not in out

    @given(name=_NAMES, value=_VALUES, inert=_INERT)
    @settings(max_examples=150, deadline=None)
    def test_placeholder_inside_a_comment_never_breaks_the_body(
        self, name, value, inert
    ):
        """The regression that motivated tokenizing: a comment must be inert.

        The body must remain parsable AND the comment text must survive verbatim
        — rewriting inside a comment is how a stray quote used to corrupt the
        source downstream.
        """
        code = f"# uses $params.{name} for the window\n{inert}\n"
        out = substitute_parameters(code, {name: value})
        ast.parse(out)
        assert f"# uses $params.{name} for the window" in out

    @given(name=_NAMES, value=_VALUES)
    @settings(max_examples=100, deadline=None)
    def test_placeholder_text_in_an_ordinary_string_is_left_alone(self, name, value):
        """A quoted ``$params.x`` is data, not code, and must not be rewritten."""
        code = f"msg = '$params.{name}'\nmsg"
        out = substitute_parameters(code, {name: value})
        ast.parse(out)
        # The literal survives: evaluating the assignment yields the raw text.
        tree = ast.parse(out)
        literal = tree.body[0].value  # type: ignore[attr-defined]
        assert isinstance(literal, ast.Constant)
        assert literal.value == f"$params.{name}"


class TestSubstitutionIsTotal:
    """Partial substitution is the failure mode, so completeness is the property."""

    @given(name=_NAMES, value=_VALUES, count=st.integers(min_value=2, max_value=6))
    @settings(max_examples=100, deadline=None)
    def test_every_occurrence_is_replaced_not_just_the_first(self, name, value, count):
        """One parameter used N times must be substituted N times.

        Replacing only the first leaves a bare ``$params.name`` further down —
        a NameError at run time, which reads to the agent as a broken script
        rather than as a missing argument.
        """
        lines = [f"v{i} = $params.{name}" for i in range(count)]
        code = "\n".join(lines) + "\nv0"
        out = substitute_parameters(code, {name: value})
        ast.parse(out)
        assert "$params" not in out
        assert out.count(f"params[{name!r}]") == count

    @given(names=st.lists(_NAMES, min_size=2, max_size=5, unique=True))
    @settings(max_examples=100, deadline=None)
    def test_several_distinct_parameters_all_substitute(self, names):
        code = "\n".join(f"v{i} = $params.{n}" for i, n in enumerate(names)) + "\nv0"
        out = substitute_parameters(code, dict.fromkeys(names, 1))
        ast.parse(out)
        assert "$params" not in out
        for n in names:
            assert f"params[{n!r}]" in out


class TestDiscoveryMatchesSubstitution:
    """The names we ADVERTISE must be exactly the names we REQUIRE.

    ``scripts.write`` validates the caller's params against
    ``referenced_parameter_names``, while the executor substitutes with
    ``substitute_parameters``. If those two disagree the script passes
    validation and then dies at run time (or vice versa: a param the user must
    supply is never surfaced). They are separate functions over the same token
    stream, so this agreement is exactly the kind of thing that silently drifts.
    """

    @given(names=st.lists(_NAMES, min_size=1, max_size=5, unique=True))
    @settings(max_examples=100, deadline=None)
    def test_discovered_names_are_sufficient_to_substitute(self, names):
        code = "\n".join(f"v{i} = $params.{n}" for i, n in enumerate(names)) + "\nv0"
        discovered = referenced_parameter_names(code)
        assert discovered == set(names)
        # Supplying exactly the discovered set must be enough — no ValueError.
        out = substitute_parameters(code, dict.fromkeys(discovered, 0))
        ast.parse(out)
        assert "$params" not in out

    @given(name=_NAMES, inert=_INERT)
    @settings(max_examples=100, deadline=None)
    def test_comment_only_mention_is_neither_discovered_nor_required(self, name, inert):
        """A name mentioned ONLY in a comment must not be demanded of the user.

        Requiring it would make an explanatory comment a breaking change to the
        script's signature.
        """
        code = f"# see $params.{name}\n{inert}\n"
        assert referenced_parameter_names(code) == set()
        # And substitution with NO params must therefore succeed.
        out = substitute_parameters(code, {})
        ast.parse(out)


class TestMissingParameterIsAnHonestError:
    @given(name=_NAMES)
    @settings(max_examples=100, deadline=None)
    def test_an_executable_placeholder_with_no_value_raises_by_name(self, name):
        """The error must name the parameter, or the agent cannot fix it."""
        code = f"x = $params.{name}\nx"
        with pytest.raises(ValueError, match=name):
            substitute_parameters(code, {})


class TestMalformedSourceIsNotMasked:
    @given(name=_NAMES)
    @settings(max_examples=50, deadline=None)
    def test_unterminated_string_is_returned_intact(self, name):
        """Tokenization fails on an incomplete triple-quote.

        The contract is to hand the source back UNCHANGED so Python's own parser
        reports the real syntax error — masking it as a parameter problem sent
        the agent looking in the wrong place entirely.
        """
        code = f'x = $params.{name}\ns = """unterminated\n'
        assert substitute_parameters(code, {name: 1}) == code
        assert referenced_parameter_names(code) == set()


def _run(code: str, params: dict) -> object:
    """Substitute, then EXECUTE, returning the value of the trailing expression.

    Asserting on the substituted TEXT is weak: it cannot tell a correct
    "left inside a string on purpose" from a broken "failed to replace". Running
    the result and checking the VALUE is the only check that distinguishes them,
    and it is also what the script executor actually does with the output.
    """
    substituted = substitute_parameters(code, params)
    tree = ast.parse(substituted)
    namespace: dict = {"params": params}
    exec(  # noqa: S102 - executing our own substituted fixture, by design
        compile(ast.Module(body=tree.body[:-1], type_ignores=[]), "<t>", "exec"),
        namespace,
    )
    final = tree.body[-1]
    assert isinstance(final, ast.Expr)
    return eval(  # noqa: S307 - same
        compile(ast.Expression(final.value), "<t>", "eval"), namespace
    )


class TestSubstitutedCodeActuallyRuns:
    """End-to-end: the substituted body must EVALUATE to the right value.

    These shapes were found by probing the tokenizer by hand for places a
    ``$params`` reference can legally appear. They are kept because each one is a
    context where a naive text replace (or a naive "no ``$params`` left" check)
    gets the wrong answer: in the first four the placeholder text is DATA and must
    survive verbatim, while in the rest it is CODE and must be replaced.
    """

    @pytest.mark.parametrize(
        ("code", "params", "expected"),
        [
            # Placeholder text as DATA — must survive untouched.
            ('x = """$params.n"""\nx', {}, "$params.n"),
            ("x = r'$params.n'\nx", {}, "$params.n"),
            ('x = "$params.caf\u00e9"\nx', {}, "$params.caf\u00e9"),
            ("x = 1  # $params.n\nx", {}, 1),
            # Placeholder as CODE — must be replaced, in every position.
            ('x = f"{$params.n}"\nx', {"n": 5}, "5"),
            ("d = {$params.n: 1}\nd", {"n": "k"}, {"k": 1}),
            ("x = $params.n.bit_length()\nx", {"n": 8}, 4),
            ("x = $params.n[0]\nx", {"n": [7]}, 7),
            ("x = $params.a + $params.b\nx", {"a": 1, "b": 2}, 3),
            ("f = lambda: $params.n\nf()", {"n": 4}, 4),
            ("x = $params.n; y = x\ny", {"n": 2}, 2),
            ("x = $params.n \\\n  + 1\nx", {"n": 1}, 2),
        ],
    )
    def test_substituted_body_evaluates_correctly(self, code, params, expected):
        assert _run(code, params) == expected
