"""The admin scripts share one Cognito-secret lookup and one health wait.

`register-servers.sh`, `register-datasets.sh` and `configure-llm-policy.sh` each
carried their own copy of the client-secret fallback chain and of the bounded
health probe, held in step by nothing but comments. The two that run from a
checkout now source `_admin-lib.sh`; `register-servers.sh` is mounted into its
Job as a single-file ConfigMap, so it carries a copy, held identical here.

The behaviour itself is covered through each script's own suite
(`test_register_datasets.py`, `test_configure_llm_policy.py`,
`test_admin_health_waits.py`, `test_register_servers_cognito.py`,
`test_register_servers_dns.py`).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPTS = Path(__file__).resolve().parents[1]
_LIB = _SCRIPTS / "_admin-lib.sh"
_FUNCTIONS = ("resolve_cognito_client_secret", "wait_for_health")

# Lines that only the shared functions contain: a script that re-grows its own
# copy of the chain or the probe matches one of these.
_MARKERS = (
    "COGNITO_MACHINE_CLIENT_SECRET}",
    "describe-user-pool-client \\",
    "--max-time 10 \\",
)


class TestAdminLib:
    @pytest.mark.parametrize("function", _FUNCTIONS)
    def test_register_servers_carries_an_identical_copy(self, function: str):
        """register-servers.sh ships as a single-file ConfigMap."""
        assert extract_function(_SCRIPTS / "register-servers.sh", function) == (
            extract_function(_LIB, function)
        )

    @pytest.mark.parametrize(
        "script", ["register-datasets.sh", "configure-llm-policy.sh"]
    )
    def test_checkout_scripts_source_the_lib_instead_of_copying_it(self, script: str):
        text = (_SCRIPTS / script).read_text()
        assert "/_admin-lib.sh" in text
        for function in _FUNCTIONS:
            assert f"{function}() {{" not in text
        for marker in _MARKERS:
            assert marker not in text, (
                f"{script} carries its own copy of {marker!r}; call the "
                "_admin-lib.sh function instead"
            )
