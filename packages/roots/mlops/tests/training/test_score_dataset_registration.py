"""ScoreDataset is an MLOps tool: the mlops server registers it, analytics doesn't.

Analytics is a pure SQL server. Config is read at import time, so each server
is built in a fresh interpreter.
"""

import os
import subprocess
import sys


def _registered_tools(module: str, env_prefix: str) -> set[str]:
    script = (
        f"from {module}.server import app, create_app; "
        "create_app(); "
        "print(','.join(sorted(app._tool_manager._tools)))"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(env_prefix)}
    env[f"{env_prefix}S3_BUCKET"] = "test-bucket"
    env[f"{env_prefix}WARDEN_URL"] = "http://localhost:8010"
    out = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout
    return set(out.strip().splitlines()[-1].split(","))


class TestScoreDatasetRegistration:
    def test_the_mlops_server_registers_it(self):
        tools = _registered_tools("fangorn.roots.mlops.training", "ROOTS_MLOPS_")

        assert "ScoreDataset" in tools

    def test_the_analytics_server_does_not(self):
        tools = _registered_tools(
            "fangorn.roots.platform.analytics", "ROOTS_ANALYTICS_"
        )

        assert "ScoreDataset" not in tools
        assert "RunSQLQuery" in tools
