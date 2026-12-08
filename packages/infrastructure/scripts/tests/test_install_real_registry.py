"""install.sh loads a bundle into a real registry that is not ECR.

``test_install_registry.py`` proves which calls install.sh makes, with every
tool stubbed. These run the real skopeo and helm against a real OCI
distribution registry on 127.0.0.1, served over TLS from a CA made for the
test, with ``aws`` and ``docker`` replaced by stubs that fail. The operator
image and every chart must land in that registry and pull back out, and a
registry that is down, or that the host does not trust, must stop the load.

The images stage is not covered: it loads tarballs with ``docker load``, and
CI runners have no docker daemon.

Needs ``registry``, ``skopeo``, ``helm`` and ``openssl``, all in the dev image.
In CI a missing tool fails the test instead of skipping it.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import shutil
import socket
import ssl
import subprocess  # nosec B404
import tarfile
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

_INSTALL_SH = Path(__file__).resolve().parents[1] / "install.sh"
_ENV = "prod"
_TOOLS = ("registry", "skopeo", "helm", "openssl", "jq")
_OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
_FAIL_STUB = '#!/bin/sh\necho "$(basename "$0") $*" >> "$STUB_LOG"\nexit 99\n'


@pytest.fixture(scope="module")
def tools() -> None:
    missing = [tool for tool in _TOOLS if shutil.which(tool) is None]
    if not missing:
        return
    message = f"needs {', '.join(missing)} on PATH (the dev image has them)"
    if os.environ.get("CI"):
        pytest.fail(message)
    pytest.skip(message)


def _run(*command: str, cwd: Path | None = None) -> None:
    subprocess.run(command, cwd=cwd, check=True, capture_output=True)  # nosec B603


@pytest.fixture
def ca(tmp_path: Path, tools: None) -> Path:
    """A CA and a certificate it signed for 127.0.0.1; returns their directory."""
    certs = tmp_path / "certs"
    certs.mkdir()
    _run(
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=install-test-ca", "-keyout", "ca.key", "-out", "ca.pem",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        cwd=certs,
    )  # fmt: skip
    _run(
        "openssl", "req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=127.0.0.1",
        "-keyout", "server.key", "-out", "server.csr",
        cwd=certs,
    )  # fmt: skip
    (certs / "san.ext").write_text(
        "subjectAltName=IP:127.0.0.1\n"
        "basicConstraints=CA:FALSE\n"
        "keyUsage=digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid,issuer\n"
    )
    _run(
        "openssl", "x509", "-req", "-in", "server.csr", "-CA", "ca.pem",
        "-CAkey", "ca.key", "-CAcreateserial", "-days", "1",
        "-extfile", "san.ext", "-out", "server.pem",
        cwd=certs,
    )  # fmt: skip
    return certs


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _get(url: str, ca_file: Path, accept: str | None = None):
    request = urllib.request.Request(url, headers={"Accept": accept} if accept else {})
    context = ssl.create_default_context(cafile=str(ca_file))
    return urllib.request.urlopen(request, context=context, timeout=10)  # nosec B310


@pytest.fixture
def registry(tmp_path: Path, ca: Path) -> Iterator[str]:
    """A distribution registry on 127.0.0.1; yields its host:port."""
    host = f"127.0.0.1:{_free_port()}"
    config = tmp_path / "registry.yml"
    config.write_text(
        json.dumps({
            "version": 0.1,
            "log": {"level": "error"},
            "storage": {"filesystem": {"rootdirectory": str(tmp_path / "data")}},
            "http": {
                "addr": host,
                "tls": {
                    "certificate": str(ca / "server.pem"),
                    "key": str(ca / "server.key"),
                },
            },
        })
    )
    log = tmp_path / "registry.log"
    with log.open("wb") as output:
        server = subprocess.Popen(  # nosec B603 B607
            ["registry", "serve", str(config)], stdout=output, stderr=output
        )
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                _get(f"https://{host}/v2/", ca / "ca.pem")
                break
            except OSError as error:
                if server.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(
                        f"registry not serving ({error}): {log.read_text()}"
                    ) from None
                time.sleep(0.2)
        yield host
    finally:
        server.terminate()
        server.wait(timeout=10)


def _blob(layout: Path, content: bytes) -> dict:
    digest = hashlib.sha256(content).hexdigest()
    (layout / "blobs" / "sha256" / digest).write_bytes(content)
    return {"digest": f"sha256:{digest}", "size": len(content)}


def _oci_image(layout: Path, tag: str) -> str:
    """Write a one-layer OCI image layout; returns its manifest digest."""
    (layout / "blobs" / "sha256").mkdir(parents=True)
    (layout / "oci-layout").write_text('{"imageLayoutVersion": "1.0.0"}')
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        payload = b"operator image payload\n"
        info = tarfile.TarInfo("payload.txt")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    layer = _blob(layout, gzip.compress(raw.getvalue(), mtime=0))
    config = _blob(
        layout,
        json.dumps({
            "architecture": "amd64",
            "os": "linux",
            "rootfs": {
                "type": "layers",
                "diff_ids": [f"sha256:{hashlib.sha256(raw.getvalue()).hexdigest()}"],
            },
        }).encode(),
    )
    manifest = _blob(
        layout,
        json.dumps({
            "schemaVersion": 2,
            "mediaType": _OCI_MANIFEST,
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                **config,
            },
            "layers": [
                {"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip", **layer}
            ],
        }).encode(),
    )
    (layout / "index.json").write_text(
        json.dumps({
            "schemaVersion": 2,
            "manifests": [
                {
                    "mediaType": _OCI_MANIFEST,
                    **manifest,
                    "annotations": {"org.opencontainers.image.ref.name": tag},
                }
            ],
        })
    )
    return manifest["digest"]


def _chart(workdir: Path, name: str) -> Path:
    _run("helm", "create", name, cwd=workdir)
    _run("helm", "package", name, cwd=workdir)
    return workdir / f"{name}-0.1.0.tgz"


def _tar_dir(source: Path, target: Path) -> None:
    with tarfile.open(target, "w:gz") as tar:
        for child in source.iterdir():
            tar.add(child, arcname=child.name)


@pytest.fixture
def bundle(tmp_path: Path, tools: None) -> tuple[Path, str]:
    """An operators bundle (one image, one chart) and a charts bundle.

    Returns the bundle directory and the operator image's manifest digest.
    """
    work = tmp_path / "work"
    operators = work / "operators"
    (operators / "charts").mkdir(parents=True)
    (operators / "manifest.json").write_text(
        json.dumps({"images": {"cert-manager": {"ecr_repo": "jetstack/cert-manager"}}})
    )
    digest = _oci_image(operators / "images" / "cert-manager", "v1")
    shutil.move(_chart(work, "cert-manager"), operators / "charts")
    charts = work / "charts"
    (charts / "charts").mkdir(parents=True)
    shutil.move(_chart(work, "fangorn"), charts / "charts")

    bundles = tmp_path / "bundles"
    bundles.mkdir()
    _tar_dir(operators, bundles / "fangorn-operators-1.0.tar.gz")
    _tar_dir(charts, bundles / f"fangorn-charts-{_ENV}-1.0.tar.gz")
    return bundles, digest


def _install(
    tmp_path: Path, bundles: Path, host: str, ca_file: Path | None
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run install.sh's operators and charts stages into ``host``/fangorn."""
    home = tmp_path / "home"
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    for tool in ("aws", "docker"):
        (stubs / tool).write_text(_FAIL_STUB)
        (stubs / tool).chmod(0o755)
    log = tmp_path / "stub-calls.log"
    log.touch()
    env = {
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "HOME": str(home),
        "STUB_LOG": str(log),
    }
    if ca_file is not None:
        trust = home / ".config" / "containers" / "certs.d" / host
        trust.mkdir(parents=True)
        shutil.copy(ca_file, trust / "ca.crt")
        env["SSL_CERT_FILE"] = str(ca_file)
    result = subprocess.run(  # nosec B603 B607
        [
            "bash", str(_INSTALL_SH), _ENV, "operators", "charts",
            "--registry", f"{host}/fangorn", "--bundle-dir", str(bundles),
        ],
        input="",
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )  # fmt: skip
    return result, log.read_text().splitlines()


class TestABundleLoadsIntoARealRegistry:
    def test_the_operator_image_and_every_chart_land_and_pull_back(
        self,
        tmp_path: Path,
        bundle: tuple[Path, str],
        registry: str,
        ca: Path,
    ) -> None:
        bundles, digest = bundle

        result, stub_calls = _install(tmp_path, bundles, registry, ca / "ca.pem")

        assert result.returncode == 0, result.stdout + result.stderr
        assert stub_calls == [], "install.sh called aws or docker for a non-ECR load"
        catalog = json.load(_get(f"https://{registry}/v2/_catalog", ca / "ca.pem"))
        assert set(catalog["repositories"]) == {
            f"fangorn/fangorn-{_ENV}/jetstack/cert-manager",
            f"fangorn/fangorn-{_ENV}-helm/cert-manager",
            f"fangorn/fangorn-{_ENV}-helm/fangorn",
        }
        pushed = _get(
            f"https://{registry}/v2/fangorn/fangorn-{_ENV}/jetstack/cert-manager"
            "/manifests/v1",
            ca / "ca.pem",
            accept=_OCI_MANIFEST,
        )
        assert pushed.headers["Docker-Content-Digest"] == digest
        pulled = subprocess.run(  # nosec B603 B607
            [
                "helm", "pull",
                f"oci://{registry}/fangorn/fangorn-{_ENV}-helm/fangorn",
                "--version", "0.1.0", "--destination", str(tmp_path),
            ],
            capture_output=True,
            text=True,
            env={**os.environ, "HOME": str(tmp_path / "home"),
                 "SSL_CERT_FILE": str(ca / "ca.pem")},
        )  # fmt: skip
        assert pulled.returncode == 0, pulled.stderr
        assert (tmp_path / "fangorn-0.1.0.tgz").is_file()


class TestALoadThatCannotReachTheRegistryFails:
    def test_a_registry_that_is_down_stops_the_load(
        self, tmp_path: Path, bundle: tuple[Path, str], ca: Path
    ) -> None:
        host = f"127.0.0.1:{_free_port()}"

        result, _ = _install(tmp_path, bundle[0], host, ca / "ca.pem")

        assert result.returncode != 0, result.stdout
        assert "Install Complete" not in result.stdout

    def test_a_registry_the_host_does_not_trust_stops_the_load(
        self, tmp_path: Path, bundle: tuple[Path, str], registry: str, ca: Path
    ) -> None:
        result, _ = _install(tmp_path, bundle[0], registry, None)

        assert result.returncode != 0, result.stdout
        assert "Install Complete" not in result.stdout
        catalog = json.load(_get(f"https://{registry}/v2/_catalog", ca / "ca.pem"))
        assert catalog["repositories"] == []
