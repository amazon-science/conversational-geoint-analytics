"""Review-slot gateway clients reach Envoy through a port-forward, not its NLB.

VPC Block Public Access (``block-ingress``) in the review accounts drops every
internet-initiated connection into the review VPCs, so CI runners can no longer
reach the gateway's internet-facing load balancer. The EKS API is outside the
VPC, so the clients port-forward through it (``gateway-tunnel.sh``) and talk to
``http://localhost:3000``, the URL local development and the integration
fixtures already default to.

These tests drive the shipped scripts with kubectl stubbed: the stub's
``port-forward`` serves HTTP on the requested local port, standing in for the
gateway.
"""

from __future__ import annotations

import socket
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_REPO = _SCRIPTS.parents[2]
_TUNNEL = _SCRIPTS / "gateway-tunnel.sh"
_DISCOVER = _SCRIPTS / "discover-endpoint.sh"
_DEPLOY_FANGORN = _SCRIPTS / "helm-deploy-fangorn.sh"

_SVC = "envoy-fangorn-gateway-fangorn-e6cbe3cb"


@pytest.fixture
def kubectl_stub(tmp_path: Path) -> Path:
    """A PATH dir whose kubectl names the gateway Service and serves port-forwards."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "kubectl"
    stub.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{tmp_path}/kubectl.calls"\n'
        'case "$1" in\n'
        f"  get) echo -n {_SVC} ;;\n"
        '  port-forward) port="${5%%:*}"\n'
        f'    exec "{sys.executable}" -m http.server "$port" --bind 127.0.0.1 ;;\n'
        "esac\n"
    )
    stub.chmod(0o755)
    return bin_dir


@pytest.fixture
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _bash(script: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), **env},
        timeout=90,
    )


def _status(port: int) -> str:
    return f'curl -s -o /dev/null -m 5 -w "%{{http_code}}" http://localhost:{port}/'


class TestTheTunnel:
    def test_it_forwards_to_the_gateway_service_and_answers(
        self, kubectl_stub: Path, free_port: int, tmp_path: Path
    ) -> None:
        result = _bash(
            f'. "{_TUNNEL}" && echo "code=$({_status(free_port)})"',
            {
                "PATH": f"{kubectl_stub}:/usr/bin:/bin",
                "GATEWAY_TUNNEL_PORT": str(free_port),
                "GATEWAY_TUNNEL_LOG": str(tmp_path / "tunnel.log"),
            },
        )
        assert result.returncode == 0, result.stderr
        assert "code=200" in result.stdout
        calls = (tmp_path / "kubectl.calls").read_text()
        assert f"port-forward -n fangorn-gateway svc/{_SVC} {free_port}:3000" in calls

    def test_a_dropped_forward_is_restarted(
        self, kubectl_stub: Path, free_port: int, tmp_path: Path
    ) -> None:
        result = _bash(
            f'. "{_TUNNEL}" && kill "$(cat "$GATEWAY_TUNNEL_PIDFILE")" && sleep 3 '
            f'&& echo "code=$({_status(free_port)})"',
            {
                "PATH": f"{kubectl_stub}:/usr/bin:/bin",
                "GATEWAY_TUNNEL_PORT": str(free_port),
                "GATEWAY_TUNNEL_LOG": str(tmp_path / "tunnel.log"),
            },
        )
        assert result.returncode == 0, result.stderr
        assert "code=200" in result.stdout
        assert "restarting" in (tmp_path / "tunnel.log").read_text()

    def test_a_forward_that_fails_is_restarted_under_errexit(
        self, kubectl_stub: Path, free_port: int, tmp_path: Path
    ) -> None:
        """GitLab job scripts run under ``set -eo pipefail``.

        A forward whose pod is replaced exits non-zero. Under errexit that
        used to end the restart loop itself, so the tunnel never came back.
        """
        result = _bash(
            f'set -eo pipefail; . "{_TUNNEL}"; '
            'kill -KILL "$(cat "$GATEWAY_TUNNEL_PIDFILE")"; sleep 3; '
            f'echo "code=$({_status(free_port)})"',
            {
                "PATH": f"{kubectl_stub}:/usr/bin:/bin",
                "GATEWAY_TUNNEL_PORT": str(free_port),
                "GATEWAY_TUNNEL_LOG": str(tmp_path / "tunnel.log"),
            },
        )
        assert result.returncode == 0, result.stderr
        assert "code=200" in result.stdout
        assert "exited (137); restarting" in (tmp_path / "tunnel.log").read_text()

    def test_the_forward_stops_when_the_job_shell_exits(
        self, kubectl_stub: Path, free_port: int, tmp_path: Path
    ) -> None:
        env = {
            "PATH": f"{kubectl_stub}:/usr/bin:/bin",
            "GATEWAY_TUNNEL_PORT": str(free_port),
            "GATEWAY_TUNNEL_LOG": str(tmp_path / "tunnel.log"),
        }
        assert _bash(f'. "{_TUNNEL}"', env).returncode == 0
        after = _bash(f"sleep 1; echo code=$({_status(free_port)})", env)
        assert "code=000" in after.stdout

    def test_no_gateway_service_fails_the_job(
        self, tmp_path: Path, free_port: int
    ) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "kubectl").write_text("#!/bin/bash\nexit 0\n")
        (bin_dir / "kubectl").chmod(0o755)
        result = _bash(
            f'. "{_TUNNEL}"; echo "after rc=$?"',
            {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "GATEWAY_TUNNEL_PORT": str(free_port),
            },
        )
        assert "no Envoy gateway Service" in result.stderr
        assert "after rc=1" in result.stdout


class TestDiscoverEndpoint:
    def test_tunnel_mode_points_clients_at_the_local_end(
        self, kubectl_stub: Path
    ) -> None:
        result = _bash(
            f'bash "{_DISCOVER}"',
            {
                "PATH": f"{kubectl_stub}:/usr/bin:/bin",
                "TARGET": "review21",
                "FANGORN_GATEWAY_TUNNEL": "1",
                "FANGORN_SKIP_CONFIG": "true",
                "AWS_DEFAULT_REGION": "us-east-1",
                "AWS_ACCOUNT": "123456789012",
            },
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "FANGORN_GATEWAY_URL=http://localhost:3000",
            "FANGORN_GATEWAY_TUNNEL=1",
        ]


class TestTheUiOriginMatchesTheTunnel:
    def test_tunnel_mode_sets_the_ui_gateway_url_to_localhost(self) -> None:
        text = _DEPLOY_FANGORN.read_text()
        branch = text.index('elif [[ "${FANGORN_GATEWAY_TUNNEL:-}" == "1" ]]; then')
        assert 'export GATEWAY_URL="http://localhost:3000"' in text[branch:][:400]
