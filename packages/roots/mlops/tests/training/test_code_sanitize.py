"""Tests for defensive sanitization of agent-generated training code."""

from fangorn.roots.mlops.training.services.code_sanitize import sanitize_training_code


class TestSanitizeMultiClass:
    def test_strips_multi_class_double_quoted(self):
        code = 'LogisticRegression(multi_class="ovr", max_iter=1000)'
        out, stripped = sanitize_training_code(code)
        assert stripped == ["multi_class"]
        assert "multi_class" not in out
        assert "max_iter=1000" in out
        assert out == "LogisticRegression(max_iter=1000)"

    def test_strips_multi_class_single_quoted(self):
        code = "LogisticRegression(multi_class='multinomial', C=1.0)"
        out, stripped = sanitize_training_code(code)
        assert stripped == ["multi_class"]
        assert "C=1.0" in out
        assert "multi_class" not in out

    def test_strips_multi_class_as_only_arg(self):
        code = 'clf = LogisticRegression(multi_class="auto")'
        out, stripped = sanitize_training_code(code)
        assert stripped == ["multi_class"]
        # No dangling comma / empty-comma artifacts.
        assert out == "clf = LogisticRegression()"

    def test_strips_multi_class_last_arg(self):
        code = 'LogisticRegression(max_iter=1000, multi_class="ovr")'
        out, stripped = sanitize_training_code(code)
        assert stripped == ["multi_class"]
        assert out == "LogisticRegression(max_iter=1000)"
        assert ", )" not in out and ",)" not in out

    def test_bare_identifier_value(self):
        code = "LogisticRegression(multi_class=chosen_mode, penalty='l2')"
        out, stripped = sanitize_training_code(code)
        assert stripped == ["multi_class"]
        assert "penalty='l2'" in out
        assert "multi_class" not in out

    def test_clean_code_untouched(self):
        code = "LogisticRegression(max_iter=1000, C=0.5)"
        out, stripped = sanitize_training_code(code)
        assert stripped == []
        assert out == code

    def test_empty_code(self):
        out, stripped = sanitize_training_code("")
        assert out == ""
        assert stripped == []

    def test_realistic_multiline_script(self):
        code = (
            "from sklearn.linear_model import LogisticRegression\n"
            "import mlflow\n"
            'clf = LogisticRegression(multi_class="multinomial", max_iter=1000, '
            "solver='lbfgs')\n"
            "clf.fit(X, y)\n"
        )
        out, stripped = sanitize_training_code(code)
        assert stripped == ["multi_class"]
        assert "multi_class" not in out
        # Surrounding kwargs and code survive intact.
        assert "max_iter=1000" in out
        assert "solver='lbfgs'" in out
        assert "clf.fit(X, y)" in out
        assert "import mlflow" in out
