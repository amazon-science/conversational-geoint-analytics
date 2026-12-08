"""The CDK phase's `npm ci` must reach the registry the operator configured.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

bootstrap-env.sh and deploy-aws.sh both install the root npm workspace before
`cdk deploy`. With no public internet that install only works against a mirror.
The operator names the mirror once, as NPM_REGISTRY in
docker/build-sources.local.env, and puts a private CA in docker/ca/; the image
builds read both, so the deploy's npm has to as well. A failure has to name
those settings rather than leave npm's raw network error to decode.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import shutil
import ssl
import stat
import subprocess  # nosec B404
import tarfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import StreamRequestHandler, ThreadingTCPServer

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_LIB = "_build-sources-lib.sh"
_MIRROR = "https://npm.mirror.example/"
_PROBE = "fangorn-mirror-probe"
_PUBLIC_TARBALL = f"https://registry.npmjs.org/{_PROBE}/-/{_PROBE}-1.0.0.tgz"


@pytest.fixture
def stub_npm(tmp_path: Path) -> Path:
    """An `npm` on PATH that records its arguments, cwd, registry environment
    and the CA bundle Node is told to trust."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "npm-call"
    npm = bin_dir / "npm"
    npm.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "args=%s\\n" "$*" > "{record}"\n'
        f'printf "cwd=%s\\n" "$PWD" >> "{record}"\n'
        f'printf "env_registry=%s\\n" "${{npm_config_registry:-}}" >> "{record}"\n'
        f'printf "ca_path=%s\\n" "${{NODE_EXTRA_CA_CERTS:-}}" >> "{record}"\n'
        'if [[ -n "${NODE_EXTRA_CA_CERTS:-}" ]]; then\n'
        f'  cp "$NODE_EXTRA_CA_CERTS" "{tmp_path / "npm-ca"}"\n'
        "fi\n"
        'exit "${STUB_NPM_EXIT:-0}"\n'
    )
    npm.chmod(npm.stat().st_mode | stat.S_IXUSR)
    return bin_dir


@pytest.fixture
def infra(tmp_path: Path) -> Path:
    """A repo scaffold's packages/infrastructure: the build-sources scripts, which
    find the env file, docker/ca/ and the repo root from where they live, and an
    empty docker/ca/."""
    root = tmp_path / "repo" / "packages" / "infrastructure"
    (root / "scripts").mkdir(parents=True)
    (root / "docker" / "ca").mkdir(parents=True)
    for name in (_LIB, "build-sources-args.sh"):
        shutil.copy(_SCRIPTS / name, root / "scripts" / name)
    return root


def _install(
    stub_npm: Path, infra: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    clean = {
        "PATH": f"{stub_npm}:/usr/bin:/bin",
        "HOME": str(Path.home()),
        **(env or {}),
    }
    script = f'source "{infra / "scripts" / _LIB}"\ninstall_repo_npm_deps\n'
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=clean,
        check=False,
    )


def _recorded(stub_npm: Path) -> dict[str, str]:
    lines = (stub_npm.parent / "npm-call").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


class TestNpmRegistry:
    def test_the_build_sources_mirror_is_passed_to_npm_ci(
        self, stub_npm: Path, infra: Path
    ) -> None:
        (infra / "docker" / "build-sources.local.env").write_text(
            f"NPM_REGISTRY={_MIRROR}\nPIP_INDEX_URL=https://pypi.mirror.example/\n"
        )

        result = _install(stub_npm, infra)

        assert result.returncode == 0, result.stderr
        call = _recorded(stub_npm)
        assert call["args"] == f"ci --silent --registry {_MIRROR}"
        assert os.path.realpath(call["cwd"]) == os.path.realpath(infra.parent.parent)

    def test_build_sources_names_another_file(
        self, stub_npm: Path, infra: Path, tmp_path: Path
    ) -> None:
        other = tmp_path / "sources.env"
        other.write_text(f"NPM_REGISTRY={_MIRROR}\n")

        result = _install(stub_npm, infra, {"BUILD_SOURCES": str(other)})

        assert result.returncode == 0, result.stderr
        assert _recorded(stub_npm)["args"] == f"ci --silent --registry {_MIRROR}"

    def test_standard_npm_config_registry_reaches_npm_untouched(
        self, stub_npm: Path, infra: Path
    ) -> None:
        result = _install(stub_npm, infra, {"npm_config_registry": _MIRROR})

        assert result.returncode == 0, result.stderr
        call = _recorded(stub_npm)
        assert call["args"] == "ci --silent"
        assert call["env_registry"] == _MIRROR

    def test_a_bad_build_sources_file_stops_before_npm(
        self, stub_npm: Path, infra: Path
    ) -> None:
        (infra / "docker" / "build-sources.local.env").write_text("NPM_MIRROR=x\n")

        result = _install(stub_npm, infra)

        assert result.returncode != 0
        assert "unknown setting 'NPM_MIRROR'" in result.stderr
        assert not (stub_npm.parent / "npm-call").exists()


class TestPrivateCa:
    def test_npm_trusts_every_certificate_in_docker_ca(
        self, stub_npm: Path, infra: Path
    ) -> None:
        (infra / "docker" / "ca" / "mirror.pem").write_text("CERT-A\n")
        (infra / "docker" / "ca" / "proxy.crt").write_text("CERT-B\n")

        result = _install(stub_npm, infra)

        assert result.returncode == 0, result.stderr
        trusted = (stub_npm.parent / "npm-ca").read_text()
        assert "CERT-A" in trusted
        assert "CERT-B" in trusted
        assert not Path(_recorded(stub_npm)["ca_path"]).exists()

    def test_no_certificates_leave_node_trust_alone(
        self, stub_npm: Path, infra: Path
    ) -> None:
        (infra / "docker" / "ca" / "README.md").write_text("not a cert\n")

        result = _install(stub_npm, infra)

        assert result.returncode == 0, result.stderr
        assert _recorded(stub_npm)["ca_path"] == ""

    def test_an_operators_own_extra_ca_is_kept(
        self, stub_npm: Path, infra: Path, tmp_path: Path
    ) -> None:
        own = tmp_path / "proxy-ca.pem"
        own.write_text("CERT-OWN\n")
        (infra / "docker" / "ca" / "mirror.pem").write_text("CERT-A\n")

        result = _install(stub_npm, infra, {"NODE_EXTRA_CA_CERTS": str(own)})

        assert result.returncode == 0, result.stderr
        trusted = (stub_npm.parent / "npm-ca").read_text()
        assert "CERT-OWN" in trusted
        assert "CERT-A" in trusted
        assert own.read_text() == "CERT-OWN\n"

    def test_without_docker_ca_an_operators_extra_ca_reaches_npm_untouched(
        self, stub_npm: Path, infra: Path, tmp_path: Path
    ) -> None:
        own = tmp_path / "proxy-ca.pem"
        own.write_text("CERT-OWN\n")

        result = _install(stub_npm, infra, {"NODE_EXTRA_CA_CERTS": str(own)})

        assert result.returncode == 0, result.stderr
        assert _recorded(stub_npm)["ca_path"] == str(own)


class TestFailure:
    def test_failure_names_the_mirror_and_ca_settings(
        self, stub_npm: Path, infra: Path
    ) -> None:
        result = _install(stub_npm, infra, {"STUB_NPM_EXIT": "1"})

        assert result.returncode != 0
        assert "NPM_REGISTRY in" in result.stderr
        assert "build-sources.local.env" in result.stderr
        assert "npm_config_registry" in result.stderr
        assert "docker/ca/" in result.stderr


@pytest.mark.parametrize("script", ["bootstrap-env.sh", "deploy-aws.sh"])
def test_the_cdk_phase_installs_through_the_build_sources(script: str) -> None:
    text = (_SCRIPTS / script).read_text()
    assert f'source "$SCRIPT_DIR/{_LIB}"' in text
    assert "install_repo_npm_deps" in text


def _real_tool(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        message = f"needs {name} on PATH (the dev image has it)"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    return found


def _probe_tarball() -> bytes:
    """The probe package's tarball, byte-identical on every call."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        manifest = json.dumps({"name": _PROBE, "version": "1.0.0"}).encode()
        info = tarfile.TarInfo("package/package.json")
        info.size = len(manifest)
        tar.addfile(info, io.BytesIO(manifest))
    return gzip.compress(raw.getvalue(), mtime=0)


class _Mirror(ThreadingHTTPServer):
    """An npm registry on 127.0.0.1 serving one package; records each path."""

    def __init__(self, tarball: bytes) -> None:
        self.tarball = tarball
        self.requests: list[str] = []
        super().__init__(("127.0.0.1", 0), _MirrorHandler)


class _MirrorHandler(BaseHTTPRequestHandler):
    server: _Mirror

    def do_GET(self) -> None:  # noqa: N802
        self.server.requests.append(self.path)
        if self.path.endswith(".tgz"):
            body, kind = self.server.tarball, "application/octet-stream"
        else:
            body, kind = json.dumps({"name": _PROBE}).encode(), "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return


class _PublicRoute(ThreadingTCPServer):
    """A proxy that refuses every request and records where it was headed.

    Every route off 127.0.0.1 goes through it, so it sees any attempt to reach
    the public registry without letting one succeed.
    """

    daemon_threads = True

    def __init__(self) -> None:
        self.requests: list[str] = []
        super().__init__(("127.0.0.1", 0), _PublicRouteHandler)


class _PublicRouteHandler(StreamRequestHandler):
    server: _PublicRoute

    def handle(self) -> None:
        self.server.requests.append(self.rfile.readline().decode().strip())
        self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")


@pytest.fixture
def public_route() -> Iterator[_PublicRoute]:
    server = _PublicRoute()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def mirror_ca(tmp_path: Path) -> Path:
    """A CA and a 127.0.0.1 certificate it signed; returns their directory."""
    openssl = _real_tool("openssl")
    certs = tmp_path / "certs"
    certs.mkdir()

    def run(*args: str) -> None:
        subprocess.run([openssl, *args], cwd=certs, check=True, capture_output=True)  # nosec B603

    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=npm-mirror-test-ca", "-keyout", "ca.key", "-out", "ca.pem")  # fmt: skip
    run("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=127.0.0.1",
        "-keyout", "server.key", "-out", "server.csr")  # fmt: skip
    (certs / "san.ext").write_text("subjectAltName=IP:127.0.0.1\n")
    run("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
        "-CAcreateserial", "-days", "1", "-extfile", "san.ext", "-out", "server.pem")  # fmt: skip
    return certs


@pytest.fixture
def mirror(mirror_ca: Path) -> Iterator[_Mirror]:
    server = _Mirror(_probe_tarball())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(mirror_ca / "server.pem", mirror_ca / "server.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def workspace(infra: Path) -> Path:
    """The scaffold's repo root as an npm project locked to one public package."""
    root = infra.parent.parent
    tarball = _probe_tarball()
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(tarball).digest()).decode()
    (root / "package.json").write_text(
        json.dumps({"name": "scaffold", "version": "1.0.0",
                    "dependencies": {_PROBE: "1.0.0"}})
    )  # fmt: skip
    (root / "package-lock.json").write_text(
        json.dumps({
            "name": "scaffold",
            "version": "1.0.0",
            "lockfileVersion": 3,
            "requires": True,
            "packages": {
                "": {"name": "scaffold", "version": "1.0.0",
                     "dependencies": {_PROBE: "1.0.0"}},
                f"node_modules/{_PROBE}": {"version": "1.0.0",
                                           "resolved": _PUBLIC_TARBALL,
                                           "integrity": integrity},
            },
        })
    )  # fmt: skip
    return root


def _real_npm_ci(
    infra: Path, tmp_path: Path, public_route: _PublicRoute
) -> subprocess.CompletedProcess[str]:
    """Run install_repo_npm_deps with the real npm and no way to the internet.

    Only 127.0.0.1 bypasses the proxy, and the proxy refuses everything, so
    a request that is not to the local mirror fails instead of reaching
    registry.npmjs.org, and the proxy records that it was tried.
    """
    npm_dir = str(Path(_real_tool("npm")).parent)
    host, port = public_route.server_address[:2]
    dead_proxy = f"http://{host}:{port}"
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (tmp_path / "global-npmrc").touch()
    clean = {
        "PATH": f"{npm_dir}:/usr/bin:/bin",
        "HOME": str(home),
        "NPM_CONFIG_GLOBALCONFIG": str(tmp_path / "global-npmrc"),
        "npm_config_cache": str(tmp_path / "npm-cache"),
        "npm_config_proxy": dead_proxy,
        "npm_config_https_proxy": dead_proxy,
        "npm_config_noproxy": "127.0.0.1",
        "npm_config_fetch_retries": "0",
        "npm_config_audit": "false",
        "npm_config_fund": "false",
        "npm_config_update_notifier": "false",
    }
    script = f'source "{infra / "scripts" / _LIB}"\ninstall_repo_npm_deps\n'
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=clean,
        check=False,
        timeout=300,
    )


def _point_at(infra: Path, mirror: _Mirror) -> None:
    host, port = mirror.server_address[:2]
    (infra / "docker" / "build-sources.local.env").write_text(
        f"NPM_REGISTRY=https://{host}:{port}/\n"
    )


class TestARealNpmCiWithNoPublicRegistry:
    """The real npm ci, with npmjs.org unreachable, installs only from the mirror."""

    def test_the_mirror_and_its_ca_install_the_locked_package(
        self,
        infra: Path,
        workspace: Path,
        mirror: _Mirror,
        mirror_ca: Path,
        public_route: _PublicRoute,
        tmp_path: Path,
    ) -> None:
        _point_at(infra, mirror)
        shutil.copy(mirror_ca / "ca.pem", infra / "docker" / "ca" / "mirror.pem")

        result = _real_npm_ci(infra, tmp_path, public_route)

        assert result.returncode == 0, result.stdout + result.stderr
        assert (workspace / "node_modules" / _PROBE / "package.json").is_file()
        assert f"/{_PROBE}/-/{_PROBE}-1.0.0.tgz" in mirror.requests
        assert public_route.requests == []

    def test_a_mirror_behind_an_untrusted_ca_fails_naming_docker_ca(
        self,
        infra: Path,
        workspace: Path,
        mirror: _Mirror,
        public_route: _PublicRoute,
        tmp_path: Path,
    ) -> None:
        _point_at(infra, mirror)

        result = _real_npm_ci(infra, tmp_path, public_route)

        assert result.returncode != 0
        assert "docker/ca/" in result.stderr
        assert mirror.requests == []
        assert not (workspace / "node_modules" / _PROBE).exists()
        assert public_route.requests == []

    def test_a_bad_build_sources_file_never_tries_any_registry(
        self,
        infra: Path,
        workspace: Path,
        mirror: _Mirror,
        public_route: _PublicRoute,
        tmp_path: Path,
    ) -> None:
        (infra / "docker" / "build-sources.local.env").write_text("NPM_MIRROR=x\n")

        result = _real_npm_ci(infra, tmp_path, public_route)

        assert result.returncode != 0
        assert mirror.requests == []
        assert public_route.requests == []
        assert not (workspace / "node_modules").exists()

    def test_with_no_mirror_set_npm_tries_public_and_says_where_to_set_one(
        self,
        infra: Path,
        workspace: Path,
        mirror: _Mirror,
        public_route: _PublicRoute,
        tmp_path: Path,
    ) -> None:
        result = _real_npm_ci(infra, tmp_path, public_route)

        assert result.returncode != 0
        assert "NPM_REGISTRY in" in result.stderr
        assert any("registry.npmjs.org" in line for line in public_route.requests)
        assert mirror.requests == []
        assert not (workspace / "node_modules" / _PROBE).exists()


def test_every_locked_package_resolves_from_the_registry_a_mirror_replaces() -> None:
    """npm swaps only registry.npmjs.org for the mirror in a lockfile's
    ``resolved`` URLs, so a package locked to any other host would be fetched
    from that host, past the mirror."""
    lock = json.loads((_SCRIPTS.parents[2] / "package-lock.json").read_text())
    elsewhere = sorted(
        path
        for path, entry in lock["packages"].items()
        if entry.get("resolved", "").startswith("http")
        and not entry["resolved"].startswith("https://registry.npmjs.org/")
    )
    assert elsewhere == []
