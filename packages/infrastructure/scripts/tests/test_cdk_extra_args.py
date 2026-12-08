"""A CDK context value must reach `cdk` as exactly one, unaltered argument.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The deployment config's CDK context travels to `cdk deploy` as one string,
`CDK_EXTRA_ARGS`, rendered by `values-generator.ts --cdk-context` as
shell-quoted words (`-c 'key=value'`, a quote inside a value escaped `'\\''`).
That string is only correct if whoever runs `cdk` splits it the way a shell
would. `deploy-aws.sh` (the desktop deploy) once expanded it unquoted, so word
splitting passed each quote through literally and CDK read the key as `'key`.

It is exercised end to end here with a fake `npx` that records the argv it
receives, against generator output produced by the real formatter.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_INFRA = _REPO / "packages" / "infrastructure"
_AWS_DIR = _INFRA / "aws"
_DEPLOY_AWS = _INFRA / "scripts" / "deploy-aws.sh"

# Values a shell would split or reinterpret if the string were mishandled.
_CONTEXT = {
    "spaced": "has two spaces",
    "quoted": 'it\'s "quoted"',
    "shelly": "$HOME `id` \\back * ;",
    "plain": "serverless",
}

# Records every `npx` invocation NUL-separated, one record per line of a log.
# A `values-generator.ts` invocation answers with the canned context instead.
_FAKE_NPX = """#!/usr/bin/env bash
if [[ "$*" == *values-generator.ts* ]]; then
    printf '%s' "$FAKE_CDK_CONTEXT"
    exit 0
fi
printf '%s\\0' "$@" > "$NPX_ARGV_LOG"
"""


def _formatted_context() -> str:
    """CDK_EXTRA_ARGS exactly as the real formatter renders `_CONTEXT`."""
    script = (
        'import { formatCdkContextArgs } from "./lib/outputs/cdk-context-args";'
        "process.stdout.write(formatCdkContextArgs(JSON.parse(process.argv[1])));"
    )
    result = subprocess.run(  # nosec B607
        ["npx", "--no-install", "tsx", "-e", script, json.dumps(_CONTEXT)],
        capture_output=True,
        text=True,
        cwd=str(_AWS_DIR),
        timeout=60,
        check=True,
    )
    return result.stdout


def _context_pairs(argv: list[str]) -> dict[str, str]:
    """The `key=value` operands of every `-c` flag in a recorded argv."""
    pairs: dict[str, str] = {}
    for flag, operand in zip(argv, argv[1:], strict=False):
        if flag == "-c":
            key, _, value = operand.partition("=")
            pairs[key] = value
    return pairs


def _recorded_argv(log: Path) -> list[str]:
    return log.read_bytes().decode().split("\0")[:-1]


@pytest.fixture(scope="module")
def generated_args() -> str:
    """The generator-format CDK_EXTRA_ARGS for the awkward context above."""
    return _formatted_context()


@pytest.fixture
def fake_bin(tmp_path: Path):
    """A PATH dir whose `npx` records argv and whose `npm` does nothing."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("npx", _FAKE_NPX), ("npm", "#!/usr/bin/env bash\n")):
        tool = bin_dir / name
        tool.write_text(body)
        tool.chmod(0o755)
    yield bin_dir


def _env(fake_bin: Path, log: Path, **extra: str) -> dict[str, str]:
    return {
        "PATH": f"{fake_bin}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(Path.home()),
        "NPX_ARGV_LOG": str(log),
        **extra,
    }


class TestDesktopDeploy:
    def test_each_context_value_reaches_cdk_as_one_argument(
        self, fake_bin: Path, tmp_path: Path, generated_args: str
    ):
        log = tmp_path / "argv"
        result = subprocess.run(  # nosec B607
            ["bash", str(_DEPLOY_AWS), "--only", "cdk"],
            capture_output=True,
            text=True,
            env=_env(
                fake_bin,
                log,
                TARGET="integ",
                FANGORN_SKIP_CONFIG="true",
                AWS_ACCOUNT="123456789012",
                AWS_DEFAULT_REGION="us-east-1",
                CDK_EXTRA_ARGS=generated_args,
            ),
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        argv = _recorded_argv(log)
        assert argv[:2] == ["cdk", "deploy"]
        assert _context_pairs(argv) == {
            "environment": "integ",
            "account": "123456789012",
            "region": "us-east-1",
            **_CONTEXT,
        }


class TestPrivateContext:
    """FANGORN_CDK_CONTEXT: deployment identity kept out of cdk.json."""

    def _run(self, fake_bin: Path, tmp_path: Path, **env: str) -> list[str]:
        log = tmp_path / "argv"
        result = subprocess.run(  # nosec B607
            ["bash", str(_DEPLOY_AWS.with_name("cdk-run.sh")), "synth"],
            capture_output=True,
            text=True,
            cwd=str(_AWS_DIR),
            env=_env(fake_bin, log, **env),
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        return _recorded_argv(log)

    def test_its_values_reach_cdk_after_the_generated_context(
        self, fake_bin: Path, tmp_path: Path
    ):
        argv = self._run(
            fake_bin,
            tmp_path,
            CDK_EXTRA_ARGS="-c 'edge=nlb'",
            FANGORN_CDK_CONTEXT=(
                "-c 'iamNamePrefix=team/sub' "
                "-c 'samlMetadataUrl=https://idp.example.com/a b'"
            ),
        )

        assert argv == [
            "cdk",
            "synth",
            "-c",
            "edge=nlb",
            "-c",
            "iamNamePrefix=team/sub",
            "-c",
            "samlMetadataUrl=https://idp.example.com/a b",
        ]

    def test_unset_adds_nothing(self, fake_bin: Path, tmp_path: Path):
        assert self._run(fake_bin, tmp_path) == ["cdk", "synth"]

    def test_a_badly_quoted_value_aborts(self, fake_bin: Path, tmp_path: Path):
        result = subprocess.run(  # nosec B607
            ["bash", str(_DEPLOY_AWS.with_name("cdk-run.sh")), "synth"],
            capture_output=True,
            text=True,
            cwd=str(_AWS_DIR),
            env=_env(fake_bin, tmp_path / "argv", FANGORN_CDK_CONTEXT="-c 'open"),
            timeout=60,
        )

        assert result.returncode != 0
        assert "FANGORN_CDK_CONTEXT is not a well-quoted argument list" in result.stderr
