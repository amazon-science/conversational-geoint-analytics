"""Security tests for template execution sandbox.

Verifies the sandbox import guards, denied builtins, namespace separation and
resource limits. They steer cell code onto the SDK; they do not contain it (see
``InProcessCodeExecutor``).
"""

import pytest

from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.infrastructure.sandbox.interpreter import InProcessCodeExecutor


def _template_sandbox() -> InProcessCodeExecutor:
    """Create a sandbox matching template executor configuration."""
    return InProcessCodeExecutor(
        config=SandboxConfig.for_data_science(max_execution_time_ms=5000),
        sdk_namespaces={},
    )


class TestImportRestrictions:
    def test_cannot_import_os(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("import os")
        assert result.success is False
        assert "ImportError" in result.output or "not allowed" in result.output
        sandbox.cleanup()

    def test_cannot_import_subprocess(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("import subprocess")
        assert result.success is False
        sandbox.cleanup()

    def test_cannot_import_sys(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("import sys; sys.exit(1)")
        assert result.success is False
        sandbox.cleanup()

    def test_cannot_import_shutil(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("import shutil")
        assert result.success is False
        sandbox.cleanup()


class TestFilesystemRestrictions:
    def test_cannot_import_pathlib(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("import pathlib")
        assert result.success is False
        sandbox.cleanup()

    def test_cannot_import_io(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("import io; io.open('/etc/passwd')")
        assert result.success is False
        sandbox.cleanup()

    def test_cannot_open_a_file(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("open('/etc/passwd').read()")
        assert result.success is False
        assert "NameError: name 'open' is not defined" in result.output
        sandbox.cleanup()

    @pytest.mark.parametrize(
        "builtin", ["eval", "exec", "compile", "input", "breakpoint"]
    )
    def test_a_cell_has_no_eval_or_console_builtin(self, builtin):
        sandbox = _template_sandbox()
        result = sandbox.execute(f"{builtin}")
        assert result.success is False
        assert f"NameError: name '{builtin}' is not defined" in result.output
        sandbox.cleanup()


class TestNamespaceIsolation:
    def test_cannot_access_gateway_directly(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("print(gateway)")
        assert result.success is False
        assert "NameError" in result.output
        sandbox.cleanup()

    def test_cannot_escape_via_builtins(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("__builtins__.__import__('os')")
        # Should fail — guarded import blocks os
        assert result.success is False
        sandbox.cleanup()

    def test_namespace_isolation_between_executions(self):
        """Separate sandbox instances don't share state."""
        sandbox_a = _template_sandbox()
        sandbox_b = _template_sandbox()

        sandbox_a.execute("secret_var = 'sensitive_data'")
        result = sandbox_b.execute("print(secret_var)")
        assert result.success is False
        assert "NameError" in result.output

        sandbox_a.cleanup()
        sandbox_b.cleanup()


class TestResourceLimits:
    def test_output_truncation(self):
        sandbox = _template_sandbox()
        # Default max_output_size is 1MB; generate 2MB of output
        result = sandbox.execute("print('x' * 2_000_000)")
        assert result.success is True
        # Output should be truncated to ~1MB, not the full 2MB
        assert len(result.output) <= 1_048_576 + 100  # 1MB + truncation message
        assert len(result.output) < 2_000_000
        sandbox.cleanup()

    def test_allowed_imports_work(self):
        """Verify data science libs are available."""
        sandbox = _template_sandbox()
        result = sandbox.execute("import json; print(json.dumps({'ok': True}))")
        assert result.success is True
        assert '{"ok": true}' in result.output
        sandbox.cleanup()

    def test_numpy_available(self):
        sandbox = _template_sandbox()
        result = sandbox.execute("import numpy as np; print(np.array([1,2,3]).sum())")
        assert result.success is True
        assert "6" in result.output
        sandbox.cleanup()
