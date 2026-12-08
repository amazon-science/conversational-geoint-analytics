"""Tests for script parameter substitution."""

import pytest

from fangorn.entmoot.application.executors.script.executor import _substitute_params


class TestBasicSubstitution:
    def test_no_params_in_code(self):
        code = "x = 42\nprint(x)"
        assert _substitute_params(code, {}) == code

    def test_string_param(self):
        code = "target = $params.name"
        result = _substitute_params(code, {"name": "hello"})
        assert result == "target = params['name']"

    def test_int_param(self):
        code = "n_estimators = $params.n"
        result = _substitute_params(code, {"n": 100})
        assert result == "n_estimators = params['n']"

    def test_float_param(self):
        code = "rate = $params.rate"
        result = _substitute_params(code, {"rate": 0.01})
        assert result == "rate = params['rate']"

    def test_list_param(self):
        code = "ids = $params.ids"
        result = _substitute_params(code, {"ids": [1, 2, 3]})
        assert result == "ids = params['ids']"

    def test_dict_param(self):
        code = "config = $params.config"
        result = _substitute_params(code, {"config": {"key": "val"}})
        assert result == "config = params['config']"

    def test_multiple_params(self):
        code = "model = train($params.data, n=$params.n)"
        result = _substitute_params(code, {"data": "train.csv", "n": 50})
        assert result == "model = train(params['data'], n=params['n'])"

    def test_repeated_param(self):
        code = "a = $params.x + $params.x"
        result = _substitute_params(code, {"x": 5})
        assert result == "a = params['x'] + params['x']"


class TestEdgeCases:
    def test_missing_required_param(self):
        code = "x = $params.missing"
        with pytest.raises(
            ValueError, match="Missing required script parameter: missing"
        ):
            _substitute_params(code, {})

    def test_param_in_fstring(self):
        code = 'f"target={$params.col}"'
        result = _substitute_params(code, {"col": "SS"})
        assert result == "f\"target={params['col']}\""

    def test_compound_param_in_fstring_remains_valid_python(self):
        code = 'f"filters={$params.filters!r}"'
        result = _substitute_params(code, {"filters": {"kind": ["a", "b"]}})
        assert result == "f\"filters={params['filters']!r}\""
        compile(result, "<test>", "exec")

    def test_param_like_text_in_an_ordinary_string_is_untouched(self):
        code = 'message = "document $params.not_a_requirement"'
        assert _substitute_params(code, {}) == code

    def test_param_adjacent_to_text(self):
        code = "prefix$params_suffix"
        # No dot → no match
        assert _substitute_params(code, {}) == code

    def test_dollar_without_params(self):
        code = "$other.thing = 1"
        assert _substitute_params(code, {}) == code

    def test_empty_string_param(self):
        code = "x = $params.x"
        result = _substitute_params(code, {"x": ""})
        assert result == "x = params['x']"

    def test_none_param(self):
        code = "x = $params.x"
        result = _substitute_params(code, {"x": None})
        assert result == "x = params['x']"

    def test_injection_safety(self):
        """Parameter values are never copied into executable source."""
        evil = '"; import os; os.system("rm -rf /")'
        code = "query = $params.input"
        result = _substitute_params(code, {"input": evil})
        assert result == "query = params['input']"
        assert evil not in result

    def test_code_without_dollar_params(self):
        code = "import json\ndata = json.loads('{}')\nprint(data)"
        assert _substitute_params(code, {"unused": "val"}) == code

    def test_multiline_code_with_params(self):
        code = "x = $params.a\ny = $params.b\nprint(x + y)"
        result = _substitute_params(code, {"a": 1, "b": 2})
        assert result == ("x = params['a']\ny = params['b']\nprint(x + y)")


class TestCommentsAreNotRequirements:
    """A `$params.<name>` in a COMMENT must not make a script unrunnable.

    Substitution is textual, so the naive scan treated prose as code: any
    `# ... $params.foo ...` line raised "Missing required script parameter" and
    the whole script failed before executing a line. The authoring skill's own
    worked example documents the param in a comment directly above the code
    (`# window lifted to $params.hours`), so the agent is actively taught the
    pattern that broke.
    """

    def test_a_param_named_only_in_a_comment_is_not_required(self):
        code = "# earlier drafts used $params.threshold; now hardcoded\nx = 1\n"
        assert _substitute_params(code, {}) == code

    def test_an_executable_placeholder_is_still_required(self):
        with pytest.raises(ValueError, match="Missing required script parameter: t"):
            _substitute_params("x = $params.t\n", {})

    def test_an_executable_placeholder_is_still_substituted(self):
        assert _substitute_params("x = $params.t\n", {"t": 5}) == "x = params['t']\n"

    def test_a_trailing_hash_does_not_make_the_line_a_comment(self):
        # Code before a trailing comment still substitutes.
        assert (
            _substitute_params("x = $params.t  # note\n", {"t": 9})
            == "x = params['t']  # note\n"
        )

    def test_a_hash_inside_a_string_does_not_hide_a_real_placeholder(self):
        # Splitting on the first `#` would corrupt this line.
        assert (
            _substitute_params('s = "a # b"; y = $params.t\n', {"t": 3})
            == "s = \"a # b\"; y = params['t']\n"
        )

    def test_an_indented_comment_is_also_skipped(self):
        code = "if True:\n    # see $params.absent\n    pass\n"
        assert _substitute_params(code, {}) == code
