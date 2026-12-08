"""materialize-certs.sh — deterministic, immutable NPE/CA secret materialization.

Two layers, neither needing a cluster:

* ``--dry-run`` renders the COMPOSED secret YAML to stdout, so the exact
  immutability / provenance label / content-hash annotation / data it would
  apply is parsed and asserted here (not matched against a descriptive banner).
* the real upsert/verify paths run against a fake ``kubectl`` on PATH, so the
  create/skip/replace branches, the CA cross-namespace replication, and
  ``--verify-only`` are exercised offline.

Cert material is generated with openssl at test time — no ``.pem``/``.key``
fixtures are committed. Skips where the deploy-tier tools are absent.
"""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "materialize-certs.sh"

_MISSING_TOOLS = [
    t for t in ("yq", "kubectl", "sha256sum", "openssl") if shutil.which(t) is None
]
pytestmark = pytest.mark.skipif(
    bool(_MISSING_TOOLS), reason=f"deploy tools not on PATH: {_MISSING_TOOLS}"
)


def _openssl_self_signed(cert: Path, key: Path, cn: str) -> None:
    subprocess.run(  # nosec B603 B607
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-nodes",
            "-subj",
            f"/CN={cn}",
        ],
        check=True,
        capture_output=True,
    )


def _certs_dir(tmp_path: Path, *, ca: bool = True, client: bool = True) -> Path:
    d = tmp_path / "certs"
    d.mkdir()
    if ca:
        _openssl_self_signed(d / "ca.pem", tmp_path / "ca.key", "testca")
    if client:
        _openssl_self_signed(d / "myapi.crt", d / "myapi.key", "myapi")
    return d


def _manifest(tmp_path: Path, body: str) -> Path:
    m = tmp_path / "certs.yaml"
    m.write_text(body)
    return m


_CA_ONLY = "caBundle:\n  secretName: npe-ca-bundle\n  file: ca.pem\n"
_CA_AND_CLIENT = _CA_ONLY + (
    "clientCerts:\n"
    "  - secretName: myapi-npe-cert\n"
    "    certFile: myapi.crt\n"
    "    keyFile: myapi.key\n"
)


def _run(
    manifest: Path, certs_dir: Path | None, *, dry_run: bool, extra: list | None = None
):
    args = ["bash", str(_SCRIPT), "--manifest", str(manifest)]
    if certs_dir is not None:
        args += ["--certs-dir", str(certs_dir)]
    args += ["--namespace", "fangorn-platform"]
    if dry_run:
        args.append("--dry-run")
    args += extra or []
    return subprocess.run(args, capture_output=True, text=True, timeout=60)  # nosec B603


def _expected_hash(key_names: list[str], file_paths: list[Path]) -> str:
    h = hashlib.sha256()
    for name in key_names:
        h.update(f"{name}\n".encode())
    for p in file_paths:
        h.update(p.read_bytes())
    return h.hexdigest()


class TestDryRunComposedYaml:
    """--dry-run renders the real secret YAML — assert its load-bearing fields."""

    def test_ca_and_client_rendered(self, tmp_path: Path):
        certs = _certs_dir(tmp_path)
        manifest = _manifest(tmp_path, _CA_AND_CLIENT)
        r = _run(manifest, certs, dry_run=True)
        assert r.returncode == 0, r.stderr
        docs = {d["metadata"]["name"]: d for d in yaml.safe_load_all(r.stdout) if d}
        assert set(docs) == {"npe-ca-bundle", "myapi-npe-cert"}

        for doc in docs.values():
            assert doc["immutable"] is True
            assert (
                doc["metadata"]["labels"]["app.kubernetes.io/managed-by"] == "fangorn"
            )

        ca = docs["npe-ca-bundle"]
        assert set(ca["data"]) == {"ca.pem"}
        assert base64.b64decode(ca["data"]["ca.pem"]) == (certs / "ca.pem").read_bytes()
        assert ca["metadata"]["annotations"][
            "fangorn.io/content-hash"
        ] == _expected_hash(["ca.pem"], [certs / "ca.pem"])

        client = docs["myapi-npe-cert"]
        assert set(client["data"]) == {"tls.crt", "tls.key"}
        assert (
            base64.b64decode(client["data"]["tls.crt"])
            == (certs / "myapi.crt").read_bytes()
        )
        assert client["metadata"]["annotations"][
            "fangorn.io/content-hash"
        ] == _expected_hash(
            ["tls.crt", "tls.key"], [certs / "myapi.crt", certs / "myapi.key"]
        )


class TestMaterialValidation:
    def test_mismatched_cert_and_key_fails(self, tmp_path: Path):
        certs = _certs_dir(tmp_path)
        # A key from an unrelated keypair — a file, non-empty, but not this cert's.
        _openssl_self_signed(tmp_path / "other.crt", certs / "myapi.key2", "other")
        manifest = _manifest(
            tmp_path,
            "clientCerts:\n"
            "  - secretName: x\n"
            "    certFile: myapi.crt\n"
            "    keyFile: myapi.key2\n",
        )
        r = _run(manifest, certs, dry_run=True)
        assert r.returncode != 0
        assert "do not match" in r.stderr

    def test_non_pem_ca_fails(self, tmp_path: Path):
        certs = _certs_dir(tmp_path, ca=False, client=False)
        (certs / "ca.pem").write_text("not a certificate\n")
        manifest = _manifest(tmp_path, _CA_ONLY)
        r = _run(manifest, certs, dry_run=True)
        assert r.returncode != 0
        assert "not a valid PEM certificate" in r.stderr

    def test_missing_ca_secret_name_fails(self, tmp_path: Path):
        certs = _certs_dir(tmp_path, client=False)
        manifest = _manifest(tmp_path, "caBundle:\n  file: ca.pem\n")
        r = _run(manifest, certs, dry_run=True)
        assert r.returncode != 0
        assert "caBundle.secretName missing" in r.stderr

    def test_missing_client_secret_name_fails(self, tmp_path: Path):
        certs = _certs_dir(tmp_path, ca=False)
        manifest = _manifest(
            tmp_path,
            "clientCerts:\n  - certFile: myapi.crt\n    keyFile: myapi.key\n",
        )
        r = _run(manifest, certs, dry_run=True)
        assert r.returncode != 0
        assert "clientCerts[0].secretName missing" in r.stderr

    def test_misspelled_ca_file_key_fails(self, tmp_path: Path):
        # A misspelled `file` key must fail loudly, not fall through the
        # partial-material branch and silently verify (the yq `// ""` guard).
        certs = _certs_dir(tmp_path, client=False)
        manifest = _manifest(tmp_path, "caBundle:\n  secretName: x\n  filex: ca.pem\n")
        r = _run(manifest, certs, dry_run=True)
        assert r.returncode != 0
        assert "caBundle.file missing" in r.stderr

    def test_misspelled_client_file_key_fails(self, tmp_path: Path):
        certs = _certs_dir(tmp_path, ca=False)
        manifest = _manifest(
            tmp_path,
            "clientCerts:\n  - secretName: x\n    certfile: myapi.crt\n    keyFile: myapi.key\n",
        )
        r = _run(manifest, certs, dry_run=True)
        assert r.returncode != 0
        assert "certFile/keyFile missing" in r.stderr


class TestFailLoud:
    def test_empty_file_fails(self, tmp_path: Path):
        d = tmp_path / "certs"
        d.mkdir()
        (d / "ca.pem").write_text("")
        manifest = _manifest(tmp_path, "caBundle:\n  secretName: x\n  file: ca.pem\n")
        r = _run(manifest, d, dry_run=True)
        assert r.returncode != 0
        assert "is empty" in r.stderr

    def test_missing_file_fails(self, tmp_path: Path):
        d = tmp_path / "certs"
        d.mkdir()
        manifest = _manifest(tmp_path, "caBundle:\n  secretName: x\n  file: ca.pem\n")
        r = _run(manifest, d, dry_run=True)
        assert r.returncode != 0
        assert "not found" in r.stderr

    def test_missing_manifest_fails(self, tmp_path: Path):
        r = _run(tmp_path / "nope.yaml", tmp_path, dry_run=True)
        assert r.returncode != 0
        assert "manifest not found" in r.stderr


# Fake kubectl: renders a --dry-run=client secret, answers get/get-namespace from
# env, and logs delete/create/replace so the upsert branches are observable.
_FAKE_KUBECTL = r"""#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
log = os.environ["KUBECTL_LOG"]

def rec(line):
    with open(log, "a") as f:
        f.write(line + "\n")

def ns_of(a):
    return a[a.index("-n") + 1] if "-n" in a else "?"

if args[:3] == ["create", "secret", "generic"] and "--dry-run=client" in args:
    name = args[3]
    sys.stdout.write(
        "apiVersion: v1\nkind: Secret\n"
        f"metadata:\n  name: {name}\ntype: Opaque\ndata: {{}}\n"
    )
    sys.exit(0)

if args[:2] == ["get", "namespace"]:
    present = os.environ.get("NS_PRESENT", "").split(",")
    sys.exit(0 if args[2] in present else 1)

if args[:2] == ["get", "secret"]:
    jp = next((a for a in args if "jsonpath" in a), "")
    if jp:
        if os.environ.get("EXISTS") != "1":
            sys.exit(1)  # object not found → kubectl errors
        if "managed-by" in jp:  # verify_secret provenance probe
            if os.environ.get("UNSTAMPED") == "1":
                sys.stdout.write("|")  # exists but not fangorn-stamped
            else:
                sys.stdout.write("fangorn|" + (os.environ.get("EXISTING_HASH") or "abc123"))
        else:
            sys.stdout.write(os.environ.get("EXISTING_HASH", ""))
        sys.exit(0)
    sys.exit(0 if os.environ.get("EXISTS") == "1" else 1)

if args[:2] == ["delete", "secret"]:
    rec(f"delete {args[2]} {ns_of(args)}")
    sys.exit(0)

if args[:1] == ["replace"] and "-f" in args:
    rec("replace-applied " + ns_of(args) + "\n" + sys.stdin.read())
    sys.exit(0)

if args[:1] == ["create"] and "-f" in args:
    rec("create-applied " + ns_of(args) + "\n" + sys.stdin.read())
    sys.exit(0)

sys.exit(0)
"""


class _FakeKubectl:
    def env(
        self,
        tmp_path: Path,
        *,
        exists: bool = False,
        existing_hash: str = "",
        ns_present: str = "",
        unstamped: bool = False,
    ) -> dict:
        bindir = tmp_path / "bin"
        bindir.mkdir(exist_ok=True)
        fake = bindir / "kubectl"
        fake.write_text(_FAKE_KUBECTL)
        fake.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = f"{bindir}:{env['PATH']}"
        env["KUBECTL_LOG"] = str(tmp_path / "calls.log")
        env["EXISTS"] = "1" if exists else "0"
        env["EXISTING_HASH"] = existing_hash
        env["NS_PRESENT"] = ns_present
        env["UNSTAMPED"] = "1" if unstamped else "0"
        return env

    def run(self, env: dict, manifest: Path, certs: Path | None, *, extra=None):
        args = ["bash", str(_SCRIPT), "--manifest", str(manifest)]
        if certs is not None:
            args += ["--certs-dir", str(certs)]
        args += ["--namespace", "fangorn-platform", *(extra or [])]
        return subprocess.run(  # nosec B603
            args, capture_output=True, text=True, timeout=60, env=env
        )

    def log(self, tmp_path: Path) -> str:
        p = tmp_path / "calls.log"
        return p.read_text() if p.exists() else ""


class TestUpsertLogic:
    """create / skip / replace branches against the fake kubectl."""

    def _ca(self, tmp_path: Path):
        certs = _certs_dir(tmp_path, client=False)
        manifest = _manifest(tmp_path, _CA_ONLY)
        content_hash = _expected_hash(["ca.pem"], [certs / "ca.pem"])
        return certs, manifest, content_hash

    def test_creates_when_absent(self, tmp_path: Path):
        fk = _FakeKubectl()
        certs, manifest, _ = self._ca(tmp_path)
        r = fk.run(fk.env(tmp_path, exists=False), manifest, certs)
        assert r.returncode == 0, r.stderr
        log = fk.log(tmp_path)
        assert "replace-applied fangorn-platform" in log
        assert "immutable: true" in log
        assert "app.kubernetes.io/managed-by: fangorn" in log
        assert "delete " not in log
        assert "creating" in r.stdout

    def test_skips_when_hash_matches(self, tmp_path: Path):
        fk = _FakeKubectl()
        certs, manifest, content_hash = self._ca(tmp_path)
        r = fk.run(
            fk.env(tmp_path, exists=True, existing_hash=content_hash), manifest, certs
        )
        assert r.returncode == 0, r.stderr
        assert "unchanged" in r.stdout
        assert fk.log(tmp_path) == ""

    def test_replaces_when_hash_differs(self, tmp_path: Path):
        fk = _FakeKubectl()
        certs, manifest, _ = self._ca(tmp_path)
        r = fk.run(
            fk.env(tmp_path, exists=True, existing_hash="stale"), manifest, certs
        )
        assert r.returncode == 0, r.stderr
        log = fk.log(tmp_path)
        assert "replace-applied fangorn-platform" in log
        # replace --force is atomic — no separate delete leg leaves a gap.
        assert "delete " not in log
        assert "replacing" in r.stdout


class TestMultipleAndClientOnly:
    def test_two_client_certs_both_materialized(self, tmp_path: Path):
        fk = _FakeKubectl()
        certs = _certs_dir(tmp_path, ca=False, client=False)
        _openssl_self_signed(certs / "a.crt", certs / "a.key", "a")
        _openssl_self_signed(certs / "b.crt", certs / "b.key", "b")
        manifest = _manifest(
            tmp_path,
            "clientCerts:\n"
            "  - secretName: a-cert\n    certFile: a.crt\n    keyFile: a.key\n"
            "  - secretName: b-cert\n    certFile: b.crt\n    keyFile: b.key\n",
        )
        r = fk.run(fk.env(tmp_path, exists=False), manifest, certs)
        assert r.returncode == 0, r.stderr
        log = fk.log(tmp_path)
        assert log.count("replace-applied") == 2
        assert "a-cert" in r.stdout and "b-cert" in r.stdout

    def test_client_certs_without_ca_bundle(self, tmp_path: Path):
        fk = _FakeKubectl()
        certs = _certs_dir(tmp_path, ca=False)
        manifest = _manifest(
            tmp_path,
            "clientCerts:\n"
            "  - secretName: myapi-npe-cert\n"
            "    certFile: myapi.crt\n    keyFile: myapi.key\n",
        )
        r = fk.run(fk.env(tmp_path, exists=False), manifest, certs)
        assert r.returncode == 0, r.stderr
        assert fk.log(tmp_path).count("replace-applied") == 1


class TestCaNamespaceReplication:
    """The CA bundle replicates into --ca-namespace, but only when it exists."""

    def test_replicates_into_present_extra_namespace(self, tmp_path: Path):
        fk = _FakeKubectl()
        certs = _certs_dir(tmp_path, client=False)
        manifest = _manifest(tmp_path, _CA_ONLY)
        env = fk.env(tmp_path, exists=False, ns_present="fangorn-mlops")
        r = fk.run(env, manifest, certs, extra=["--ca-namespace", "fangorn-mlops"])
        assert r.returncode == 0, r.stderr
        log = fk.log(tmp_path)
        assert "replace-applied fangorn-platform" in log
        assert "replace-applied fangorn-mlops" in log

    def test_skips_absent_extra_namespace(self, tmp_path: Path):
        fk = _FakeKubectl()
        certs = _certs_dir(tmp_path, client=False)
        manifest = _manifest(tmp_path, _CA_ONLY)
        env = fk.env(tmp_path, exists=False, ns_present="")  # mlops absent
        r = fk.run(env, manifest, certs, extra=["--ca-namespace", "fangorn-mlops"])
        assert r.returncode == 0, r.stderr
        log = fk.log(tmp_path)
        assert "replace-applied fangorn-platform" in log
        assert "fangorn-mlops" not in log
        assert "absent" in r.stderr


class TestPartialMaterial:
    """A secret whose material is absent on this runner is verified (not aborted
    on), while secrets that do have material are still materialized — so partial
    material can't fail the whole platform deploy."""

    def test_absent_client_material_verifies_only_that_secret(self, tmp_path: Path):
        fk = _FakeKubectl()
        certs = _certs_dir(tmp_path, ca=True, client=False)  # ca.pem present
        _openssl_self_signed(certs / "a.crt", certs / "a.key", "a")  # a present
        # b-cert is declared but its files are NOT on disk (partial material)
        manifest = _manifest(
            tmp_path,
            _CA_ONLY + "clientCerts:\n"
            "  - secretName: a-cert\n    certFile: a.crt\n    keyFile: a.key\n"
            "  - secretName: b-cert\n    certFile: b.crt\n    keyFile: b.key\n",
        )
        # exists=True → the absent-material secret already exists, so verify passes
        r = fk.run(fk.env(tmp_path, exists=True), manifest, certs)
        assert r.returncode == 0, r.stderr
        log = fk.log(tmp_path)
        assert log.count("replace-applied") == 2  # CA + a-cert only
        assert "b-cert" not in log  # b-cert never applied
        assert "b-cert present" in r.stdout  # b-cert verified instead
        assert "absent under" in r.stderr


class TestVerifyOnly:
    """--verify-only asserts declared secrets exist without reading cert material."""

    def test_passes_when_secret_exists(self, tmp_path: Path):
        fk = _FakeKubectl()
        manifest = _manifest(tmp_path, _CA_ONLY)
        r = fk.run(
            fk.env(tmp_path, exists=True), manifest, None, extra=["--verify-only"]
        )
        assert r.returncode == 0, r.stderr
        assert "present" in r.stdout

    def test_fails_when_secret_absent(self, tmp_path: Path):
        fk = _FakeKubectl()
        manifest = _manifest(tmp_path, _CA_ONLY)
        r = fk.run(
            fk.env(tmp_path, exists=False), manifest, None, extra=["--verify-only"]
        )
        assert r.returncode != 0
        assert "npe-ca-bundle" in r.stderr
        assert "not found" in r.stderr

    def test_needs_no_cert_material_on_disk(self, tmp_path: Path):
        fk = _FakeKubectl()
        manifest = _manifest(
            tmp_path,
            "clientCerts:\n"
            "  - secretName: myapi-npe-cert\n"
            "    certFile: absent.crt\n    keyFile: absent.key\n",
        )
        r = fk.run(
            fk.env(tmp_path, exists=True), manifest, None, extra=["--verify-only"]
        )
        assert r.returncode == 0, r.stderr
        assert "myapi-npe-cert" in r.stdout

    def test_unstamped_secret_fails_provenance(self, tmp_path: Path):
        # A secret that exists but lacks the managed-by/content-hash stamps was
        # clobbered out of band — verify must refuse it, not report it healthy.
        fk = _FakeKubectl()
        manifest = _manifest(tmp_path, _CA_ONLY)
        r = fk.run(
            fk.env(tmp_path, exists=True, unstamped=True),
            manifest,
            None,
            extra=["--verify-only"],
        )
        assert r.returncode != 0
        assert "not fangorn-managed" in r.stderr
