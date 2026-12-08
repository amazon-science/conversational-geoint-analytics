"""Tests for the edge-TLS contract in helm-deploy-gateway.sh.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

What this pins: the deploy script reads ONE edge document — from the resolved
deployment config (`FANGORN_EDGE`) if there is one, otherwise from
`/fangorn/<env>/gateway/edge` — and turns it into the gateway chart's TLS values.
The chart defaults to no TLS, so a terminating edge that fails to reach helm here
comes up HTTP-only on the plaintext port while looking healthy from every angle;
that is the failure these guard.

Two behaviours are asserted deliberately as ABSENCES:
  - no `gateway.hostname` override. The 443 listener does not depend on a
    hostname, so injecting one here would only mask a regression of that rule.
  - no sentinel decoding. An unset field is an empty string in the document, so
    there is no "none" to translate.

The script calls helm/kubectl/aws/jq; helm, kubectl and aws are stubbed on PATH
so the test is offline and asserts only the flag decision, not a real deploy.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "helm-deploy-gateway.sh"
_INFRA = Path(__file__).resolve().parents[2]

_EDGE_PARAM = "/fangorn/livetest/gateway/edge"


def _edge(**fields: object) -> str:
    """An edge document as the CDK ingress stack publishes it."""
    shape: dict[str, object] = {
        "termination": "none",
        "port": 3000,
        "hostname": "",
        "hostedZoneId": "",
        "dnsMode": "external",
        "certificateSource": "none",
        "certificateArn": "",
        "tlsSecretName": "",
        "tlsPolicy": "",
        "scheme": "internet-facing",
        "privateIps": [],
        "sourceRanges": [],
    }
    shape.update(fields)
    return json.dumps(shape)


def _run_gateway_deploy(
    tmp_path: Path,
    ssm: dict[str, str] | None = None,
    edge_env: str | None = None,
    domain: str = "fangorn-livetest.example.com",
    cluster_spec: str = "review",
    installed_443: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run helm-deploy-gateway.sh (MODE=aws) with helm/kubectl/aws stubbed.

    `aws ssm get-parameter --name X` resolves from `ssm`; a name absent from the
    dict exits non-zero, mirroring ParameterNotFound (so the script's
    absent-parameter paths are exercised). `edge_env` sets FANGORN_EDGE, standing
    in for a resolved deployment config. `installed_443` controls whether the
    stubbed live Gateway object reports a 443 listener — the script reads that,
    not `helm get values`, to decide if the installed gateway terminates TLS. The
    helm stub writes its argv to helm-args.txt and exits 0.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()

    # helm stub — record args and the CONTENTS of every -f values file, then
    # succeed. The contents matter because the templated values file is a mktemp
    # that the script removes on exit, so it cannot be read afterwards.
    cases = "\n".join(
        f"    {k!r}) cat <<'EOF'\n{v}\nEOF\n    ;;" for k, v in (ssm or {}).items()
    )
    (bindir / "helm").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == "get" && "$2" == "values" ]]; then\n'
        "  printf '%s\\n' '{}'\n"
        "  exit 0\n"
        "fi\n"
        f'printf "%s\\n" "$@" > "{tmp_path}/helm-args.txt"\n'
        f': > "{tmp_path}/helm-values.txt"\n'
        "while [[ $# -gt 0 ]]; do\n"
        '  if [[ "$1" == "-f" && -f "${2:-}" ]]; then\n'
        f'    cat "$2" >> "{tmp_path}/helm-values.txt"\n'
        "  fi\n"
        "  shift\n"
        "done\n"
        "exit 0\n"
    )
    # kubectl stub — the TLS-termination guard reads the live Gateway's 443
    # listener name via `kubectl get gateway`. Return a name only when the
    # installed gateway serves 443; everything else exits 0 with no output.
    listener_443 = "https" if installed_443 else ""
    (bindir / "kubectl").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == "get" && "$2" == "gateway" ]]; then\n'
        f'  printf "%s" "{listener_443}"\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    # aws stub — only ssm get-parameter is used by get_ssm; resolve from `ssm`.
    (bindir / "aws").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == "ssm" && "$2" == "get-parameter" ]]; then\n'
        # args: ssm get-parameter --name <NAME> --query ... --output text
        '  name="$4"\n'
        '  case "$name" in\n'
        f"{cases}\n"
        "  *) exit 1 ;;\n"
        "  esac\n"
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    for f in ("helm", "kubectl", "aws"):
        (bindir / f).chmod(0o755)

    env = {
        "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(Path.home()),
        "TARGET": "livetest",
        # `livetest` is synthetic and has no overlay of its own, so name the spec
        # whose config to use. _deploy-common refuses to GUESS one (it used to
        # default to `review`, which let a typo deploy the wrong config silently).
        "CLUSTER_SPEC": cluster_spec,
        "MODE": "aws",
        # Skip the config generator so the edge comes from the explicit inputs
        # below rather than from review.yaml.
        "FANGORN_SKIP_CONFIG": "true",
        "AWS_ACCOUNT": "123456789012",
        "AWS_DEFAULT_REGION": "us-west-2",
        "FANGORN_DOMAIN_NAME": domain,
    }
    if edge_env is not None:
        env["FANGORN_EDGE"] = edge_env
    return subprocess.run(  # nosec B607
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(_INFRA),
    )


def _helm_args(tmp_path: Path) -> str:
    p = tmp_path / "helm-args.txt"
    return p.read_text() if p.exists() else ""


def _helm_values(tmp_path: Path) -> str:
    """Concatenated contents of every values file helm was given."""
    p = tmp_path / "helm-values.txt"
    return p.read_text() if p.exists() else ""


class TestEdgeContractSource:
    """Where the edge comes from, and what happens when it comes from nowhere."""

    def test_deployment_config_wins_over_ssm(self, tmp_path):
        # The config is where the operator DECLARES the edge. A stale SSM document
        # from a previous topology must not override the declared one.
        result = _run_gateway_deploy(
            tmp_path,
            ssm={_EDGE_PARAM: _edge(termination="nlb", certificateSource="acm-issued")},
            edge_env=_edge(
                termination="envoy",
                tlsSecretName="fangorn-edge-tls",  # pragma: allowlist secret
            ),
        )
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "gateway.tlsTermination=envoy" in args
        assert "deployment config" in result.stdout

    def test_falls_back_to_the_ssm_parameter(self, tmp_path):
        # A run with no config resolved still has to configure the gateway to
        # match the load balancer CDK built.
        result = _run_gateway_deploy(
            tmp_path, ssm={_EDGE_PARAM: _edge(termination="nlb", port=443)}
        )
        assert result.returncode == 0, result.stderr
        assert "gateway.tlsTermination=nlb" in _helm_args(tmp_path)
        assert _EDGE_PARAM in result.stdout

    def test_no_contract_anywhere_means_no_edge_tls(self, tmp_path):
        # The review posture: no certificate, reached on the load balancer's own
        # address over HTTP. Must not guess a termination point.
        result = _run_gateway_deploy(tmp_path)
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "gateway.tlsTermination" not in args
        assert "no edge contract published" in result.stdout

    def test_refuses_when_a_previous_deploy_terminated_tls(self, tmp_path):
        # "No contract published" is not "no TLS wanted". An environment that was
        # serving HTTPS still carries the legacy tls-termination parameter, and
        # defaulting to none would strip its 443 listener while every pod stays
        # healthy — so refuse rather than silently downgrade it.
        result = _run_gateway_deploy(
            tmp_path,
            ssm={"/fangorn/livetest/gateway/tls-termination": "nlb"},
        )
        assert result.returncode != 0
        assert "previously terminated TLS" in result.stderr
        assert not (tmp_path / "helm-args.txt").exists()

    def test_refuses_dropping_a_live_443_listener(self, tmp_path):
        # A contract that resolves to no TLS while the installed gateway still
        # serves a 443 listener would strip it — refused by asking the live
        # Gateway object, which survives the retirement of the legacy
        # tls-termination SSM parameter the check above relies on.
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(termination="none"),
            installed_443=True,
        )
        assert result.returncode != 0
        assert "would remove" in result.stderr and "443 listener" in result.stderr
        assert not (tmp_path / "helm-args.txt").exists()

    def test_no_false_refusal_when_the_installed_443_listener_is_absent(self, tmp_path):
        # A review slot still on the mainline chart reports tlsTermination from the
        # chart DEFAULT under `helm get values -a`, even though no user value set
        # it. Keying the guard on that default refused every reused slot's no-TLS
        # deploy. Asking the live Gateway for a 443 listener (absent here) does not.
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(termination="none"),
            installed_443=False,
        )
        assert result.returncode == 0, result.stderr
        assert "gateway.tlsTermination" not in _helm_args(tmp_path)

    def test_reports_the_effective_shape(self, tmp_path):
        # An operator must be able to read what the edge will be off the deploy
        # log, rather than inferring it from a values file and an SSM parameter.
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(
                termination="nlb",
                port=443,
                hostname="h.example.com",
                certificateSource="acm-issued",
            ),
        )
        assert result.returncode == 0, result.stderr
        assert "termination=nlb" in result.stdout
        assert "port=443" in result.stdout
        assert "host=h.example.com" in result.stdout
        assert "cert=acm-issued" in result.stdout

    def test_rejects_a_malformed_contract(self, tmp_path):
        result = _run_gateway_deploy(tmp_path, edge_env="{not json")
        assert result.returncode != 0
        assert "not valid JSON" in result.stderr
        assert not (tmp_path / "helm-args.txt").exists()

    def test_rejects_an_unrecognised_termination_point(self, tmp_path):
        result = _run_gateway_deploy(tmp_path, edge_env=_edge(termination="alb"))
        assert result.returncode != 0
        assert "unrecognised edge termination" in result.stderr
        assert not (tmp_path / "helm-args.txt").exists()


class TestEnvoyTermination:
    def test_passes_termination_and_secret(self, tmp_path):
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(
                termination="envoy",
                port=443,
                hostname="h.example.com",
                tlsSecretName="fangorn-edge-tls",  # pragma: allowlist secret
                certificateSource="in-cluster-secret",
            ),
        )
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "gateway.tlsTermination=envoy" in args
        assert "gateway.tlsSecretName=fangorn-edge-tls" in args

    def test_works_with_no_hostname_at_all(self, tmp_path):
        # The bring-your-own-DNS posture: the 443 listener does not depend on a
        # hostname, so the deploy must NOT inject one to make TLS work.
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(
                termination="envoy",
                port=443,
                tlsSecretName="fangorn-edge-tls",  # pragma: allowlist secret
                certificateSource="in-cluster-secret",
            ),
            domain="",
        )
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "gateway.tlsTermination=envoy" in args
        assert "gateway.hostname" not in args

    def test_never_injects_a_hostname_even_when_one_exists(self, tmp_path):
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(
                termination="envoy",
                port=443,
                hostname="h.example.com",
                tlsSecretName="fangorn-edge-tls",  # pragma: allowlist secret
            ),
        )
        assert result.returncode == 0, result.stderr
        assert "gateway.hostname" not in _helm_args(tmp_path)

    def test_aborts_when_no_secret_is_named(self, tmp_path):
        # Envoy termination with nothing to present → fail loudly, rather than
        # deploying a gateway whose 443 listener has no certificate.
        result = _run_gateway_deploy(tmp_path, edge_env=_edge(termination="envoy"))
        assert result.returncode != 0
        assert "tlsSecretName" in (result.stderr + result.stdout)
        # helm must never have been invoked.
        assert not (tmp_path / "helm-args.txt").exists()

    def test_warns_when_the_load_balancer_also_terminates(self, tmp_path):
        # Both ends terminating means the load balancer decrypts and forwards
        # plain HTTP into a listener expecting TLS: every request fails, and
        # neither side alone shows why. The values file used here is review's own
        # values-review.yaml (CLUSTER_SPEC=review), which carries no ssl-cert — so
        # this asserts the guard is quiet when it should be.
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(
                termination="envoy",
                port=443,
                tlsSecretName="fangorn-edge-tls",  # pragma: allowlist secret
            ),
        )
        assert result.returncode == 0, result.stderr
        assert "aws-load-balancer-ssl-cert" not in result.stderr

    def test_warns_when_a_values_file_pins_a_load_balancer_certificate(self, tmp_path):
        # The complement of the quiet case above: a values file that DOES carry
        # the load balancer's ssl-cert annotation while the edge terminates at
        # Envoy must draw the warning. Asserting only the quiet direction would
        # leave a wrong grep pattern or the wrong array green with the warning
        # gone. A warning, not a failure — the deploy still goes through.
        tpl = _INFRA / "helm" / "gateway" / "values-livetest.yaml.tpl"
        try:
            tpl.write_text(
                "envoyService:\n  annotations:\n"
                "    service.beta.kubernetes.io/aws-load-balancer-ssl-cert: "
                "arn:aws:acm:us-west-2:123456789012:certificate/x\n"
            )
            result = _run_gateway_deploy(
                tmp_path,
                cluster_spec="livetest",
                edge_env=_edge(
                    termination="envoy",
                    port=443,
                    tlsSecretName="fangorn-edge-tls",  # pragma: allowlist secret
                ),
            )
            assert result.returncode == 0, result.stderr
            assert "aws-load-balancer-ssl-cert" in result.stderr, result.stderr
            # Names the .tpl the operator edits, not the deleted mktemp render.
            assert "values-livetest.yaml.tpl" in result.stderr, result.stderr
        finally:
            tpl.unlink(missing_ok=True)


class TestNlbTermination:
    def test_passes_the_termination_point_so_443_renders(self, tmp_path):
        # The chart defaults to no TLS, so `nlb` must be passed explicitly —
        # otherwise the 443 listener the load balancer forwards to never exists
        # and every HTTPS request fails at the gateway.
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(
                termination="nlb",
                port=443,
                hostname="h.example.com",
                certificateSource="acm-issued",
            ),
        )
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "gateway.tlsTermination=nlb" in args
        assert "gateway.tlsSecretName" not in args

    def test_no_tls_flags_for_a_non_terminating_edge(self, tmp_path):
        result = _run_gateway_deploy(tmp_path, edge_env=_edge(termination="none"))
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "gateway.tlsTermination" not in args
        assert "gateway.tlsSecretName" not in args

    def test_tls_policy_becomes_the_ssl_negotiation_annotation(self, tmp_path):
        # Without this the policy is inert: declared, published, and ignored. It
        # sets the load balancer's ssl-negotiation-policy annotation for nlb.
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(
                termination="nlb",
                port=443,
                hostname="h.example.com",
                certificateSource="acm-issued",
                tlsPolicy="ELBSecurityPolicy-TLS13-1-2-2021-06",
            ),
        )
        assert result.returncode == 0, result.stderr
        assert (
            "aws-load-balancer-ssl-negotiation-policy=ELBSecurityPolicy-TLS13-1-2-2021-06"
            in _helm_args(tmp_path)
        )


class TestLoadBalancerPlacement:
    """The scheme and the pinned addresses come from the SAME edge document.

    They are not separate SSM parameters: where the load balancer sits is part of
    the edge, and reading it from anywhere else is how a deploy ends up with a
    listener that does not match the load balancer in front of it.
    """

    _SCHEME_FLAG = (
        "envoyService.annotations."
        "service\\.beta\\.kubernetes\\.io/aws-load-balancer-scheme=internal"
    )
    _ADDRESSES_FLAG = (
        "envoyService.annotations."
        "service\\.beta\\.kubernetes\\.io/aws-load-balancer-private-ipv4-addresses="
    )

    def test_internal_scheme_annotates_the_service(self, tmp_path):
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(
                termination="envoy",
                port=443,
                tlsSecretName="fangorn-edge-tls",  # pragma: allowlist secret
                scheme="internal",
                privateIps=["10.0.10.20", "10.0.11.20"],
            ),
        )
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert self._SCHEME_FLAG in args, args
        # Commas separate --set list members, so the address list must arrive
        # escaped or helm reads it as several annotation keys.
        assert f"{self._ADDRESSES_FLAG}10.0.10.20\\,10.0.11.20" in args, args
        assert "pinned to private addresses: 10.0.10.20,10.0.11.20" in result.stdout

    def test_internal_scheme_without_pinned_addresses_says_so(self, tmp_path):
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=_edge(termination="none", scheme="internal", privateIps=[]),
        )
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert self._SCHEME_FLAG in args, args
        assert self._ADDRESSES_FLAG not in args, args
        assert "addresses chosen by it" in result.stdout

    def test_internet_facing_overrides_nothing(self, tmp_path):
        # Today's behavior: the per-env values file already carries the scheme and
        # the eip-allocations annotation, so the deploy must not fight it.
        result = _run_gateway_deploy(
            tmp_path, edge_env=_edge(termination="nlb", port=443, hostname="h")
        )
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "aws-load-balancer-scheme" not in args, args
        assert "private-ipv4-addresses" not in args, args

    def test_a_contract_from_an_older_deploy_defaults_to_internet_facing(
        self, tmp_path
    ):
        # A document published before the scheme existed has no `scheme` field.
        # Absent must mean today's behavior, not an internal load balancer.
        result = _run_gateway_deploy(
            tmp_path,
            edge_env=json.dumps({"termination": "nlb", "port": 443}),
        )
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "gateway.tlsTermination=nlb" in args
        assert "aws-load-balancer-scheme" not in args, args


class TestCloudFormationOutputParameters:
    """The two parameters that are CDK outputs, not declared config."""

    _TPL_FILE = _INFRA / "helm" / "gateway" / "values-livetest.yaml.tpl"

    def test_absent_parameters_do_not_abort_the_deploy(self, tmp_path):
        # Under Envoy termination there is no ACM certificate at all, so the
        # cert-ARN parameter does not exist. Reading it without tolerating
        # ParameterNotFound aborted the whole deploy under `set -e` — and only for
        # environments that have a values template, so it was invisible elsewhere.
        try:
            self._TPL_FILE.write_text("gateway:\n  hostname: ${FANGORN_DOMAIN_NAME}\n")
            result = _run_gateway_deploy(
                tmp_path,
                cluster_spec="livetest",
                edge_env=_edge(
                    termination="envoy",
                    port=443,
                    tlsSecretName="fangorn-edge-tls",  # pragma: allowlist secret
                ),
            )
            assert result.returncode == 0, result.stderr + result.stdout
            # The template was resolved and passed (helm receives the rendered
            # mktemp path, so assert on its contents rather than its name).
            assert "hostname: fangorn-livetest.example.com" in _helm_values(tmp_path)
        finally:
            self._TPL_FILE.unlink(missing_ok=True)

    def test_an_empty_load_balancer_annotation_is_refused(self, tmp_path):
        # The SSM-derived annotations are published only when they exist, but the
        # template interpolates them unconditionally. One that renders "" is worse
        # than one left out: the controller reconciles it as a request with no
        # value and wedges the Service while every pod stays healthy. Refuse rather
        # than ship it — distinct from an absent parameter, which does not abort.
        try:
            self._TPL_FILE.write_text(
                "envoyService:\n  annotations:\n"
                "    service.beta.kubernetes.io/aws-load-balancer-ssl-cert: "
                '"${ACM_CERTIFICATE_ARN}"\n'
            )
            result = _run_gateway_deploy(
                tmp_path,
                cluster_spec="livetest",
                edge_env=_edge(termination="nlb", port=443, hostname="h.example.com"),
            )
            assert result.returncode != 0
            assert "empty value" in result.stderr, result.stderr
            assert not (tmp_path / "helm-args.txt").exists()
        finally:
            self._TPL_FILE.unlink(missing_ok=True)

    def test_a_populated_annotation_is_kept(self, tmp_path):
        # The complement: when the SSM source IS published the annotation renders a
        # real value and the deploy proceeds, so the guard must not fire on it.
        cert = "arn:aws:acm:us-west-2:123456789012:certificate/abc"
        try:
            self._TPL_FILE.write_text(
                "envoyService:\n  annotations:\n"
                "    service.beta.kubernetes.io/aws-load-balancer-ssl-cert: "
                '"${ACM_CERTIFICATE_ARN}"\n'
            )
            result = _run_gateway_deploy(
                tmp_path,
                cluster_spec="livetest",
                ssm={"/fangorn/livetest/gateway/acm-certificate-arn": cert},
                edge_env=_edge(termination="nlb", port=443, hostname="h.example.com"),
            )
            assert result.returncode == 0, result.stderr
            assert f'aws-load-balancer-ssl-cert: "{cert}"' in _helm_values(tmp_path)
        finally:
            self._TPL_FILE.unlink(missing_ok=True)


class TestValuesFilePrecedence:
    """Which values file the gateway deploy picks, and in what order.

    Resolution keys on CLUSTER_SPEC and has NO fallback to another environment's
    file. Without one of its own an environment would otherwise inherit
    `values-review.yaml`, which declares the esri/ogc/stac servers (so the gateway
    routes five Services the platform chart never creates, each 500ing) and pinned
    a fixed NLB source-range allowlist (so the load balancer black-holed every
    other caller while still reporting healthy). Files are created for the
    `livetest` spec and removed around each case.
    """

    _ENV_FILE = _INFRA / "helm" / "gateway" / "values-livetest.yaml"
    _TPL_FILE = _INFRA / "helm" / "gateway" / "values-livetest.yaml.tpl"

    def _cleanup(self) -> None:
        for f in (self._ENV_FILE, self._TPL_FILE):
            f.unlink(missing_ok=True)

    def test_components_yaml_comes_before_the_env_file(self, tmp_path):
        """components.yaml must be passed FIRST so the env file can override it.

        Reversed, the global `features` defaults beat an environment that opts a
        subsystem back on: the mlops HTTPRoutes disappear while the pods keep
        running, so callers get a catch-all 307 instead of the service. That is
        not hypothetical — it broke every review verify suite once.
        """
        try:
            self._ENV_FILE.write_text("features:\n  mlops: {enabled: true}\n")
            result = _run_gateway_deploy(tmp_path, {}, cluster_spec="livetest")
            assert result.returncode == 0, result.stderr
            args = _helm_args(tmp_path)
            assert args.index("config/components.yaml") < args.index(
                "values-livetest.yaml"
            ), (
                "components.yaml is applied after the env file, so a global "
                "features default would override the env's opt-in"
            )
        finally:
            self._cleanup()

    def test_static_env_file_wins_over_tpl(self, tmp_path):
        try:
            self._ENV_FILE.write_text("envoyProxy:\n  replicas: 1\n")
            self._TPL_FILE.write_text("envoyProxy:\n  replicas: 9\n")
            result = _run_gateway_deploy(tmp_path, {}, cluster_spec="livetest")
            assert result.returncode == 0, result.stderr
            args = _helm_args(tmp_path)
            assert "values-livetest.yaml" in args
            assert "values-livetest.yaml.tpl" not in args
        finally:
            self._cleanup()

    def test_tpl_is_used_when_there_is_no_static_file(self, tmp_path):
        try:
            # No SSM parameters are stubbed, so the .tpl's ${VARS} envsubst to
            # empty. The rendered mktemp is what helm reads, so assert on its
            # CONTENTS rather than a filename.
            self._TPL_FILE.write_text("envoyProxy:\n  replicas: 9\n")
            result = _run_gateway_deploy(tmp_path, {}, cluster_spec="livetest")
            assert result.returncode == 0, result.stderr
            assert "replicas: 9" in _helm_values(tmp_path)
            assert "values-review.yaml" not in _helm_args(tmp_path)
        finally:
            self._cleanup()

    def test_the_profile_overlay_is_layered_after_the_env_file(self, tmp_path):
        """Which heavy subsystems an environment runs is platform-wide.

        The fangorn chart takes it from `clusters/<spec>/values.yaml`; the gateway
        must take it from the same place and let nothing outrank it. A gateway
        values file carrying its own copy is a higher-precedence duplicate: edit
        one side and the gateway silently renders routes for a subsystem the
        platform never deployed, or none for one it did.
        """
        cluster_dir = _INFRA / "clusters" / "livetest"
        try:
            cluster_dir.mkdir(parents=True)
            (cluster_dir / "values.yaml").write_text(
                "features:\n  mlops: {enabled: true}\n\nkarpenter:\n  enabled: true\n"
            )
            self._ENV_FILE.write_text("features:\n  mlops: {enabled: false}\n")
            result = _run_gateway_deploy(tmp_path, {}, cluster_spec="livetest")
            assert result.returncode == 0, result.stderr
            values = _helm_values(tmp_path)
            assert "values-livetest.yaml" in _helm_args(tmp_path)
            assert values.rindex("mlops: {enabled: true}") > values.rindex(
                "mlops: {enabled: false}"
            ), (
                "the gateway values file's features block was applied last, so it "
                f"overrides the platform-wide profile:\n{values}"
            )
            # Only the `features` block is taken: the rest of that file is
            # platform-shaped, and several of its keys mean different things here.
            assert "karpenter" not in values, values
            assert "Deployment profile: clusters/livetest/values.yaml" in result.stdout
        finally:
            self._cleanup()
            shutil.rmtree(cluster_dir, ignore_errors=True)

    def test_an_overlay_with_no_features_block_says_which_defaults_apply(
        self, tmp_path
    ):
        """Silence is indistinguishable from an overlay that applied.

        A scaffolded environment (clusters/template/values.yaml) declares no
        features block at all, and the difference between that and a parse that
        missed one is whether this environment's mlops routes exist.
        """
        cluster_dir = _INFRA / "clusters" / "livetest"
        try:
            cluster_dir.mkdir(parents=True)
            (cluster_dir / "values.yaml").write_text("karpenter:\n  enabled: true\n")
            self._ENV_FILE.write_text("envoyProxy:\n  replicas: 1\n")
            result = _run_gateway_deploy(tmp_path, {}, cluster_spec="livetest")
            assert result.returncode == 0, result.stderr
            assert "declares no features" in result.stdout, result.stdout
            assert "config/components.yaml defaults" in result.stdout
        finally:
            self._cleanup()
            shutil.rmtree(cluster_dir, ignore_errors=True)

    def test_a_spec_with_no_cluster_values_at_all_says_so(self, tmp_path):
        """Reported distinctly from a file that simply declares no profile.

        No file for the spec usually means CLUSTER_SPEC names an environment that
        was never scaffolded, which is a different thing to fix.
        """
        try:
            self._ENV_FILE.write_text("envoyProxy:\n  replicas: 1\n")
            result = _run_gateway_deploy(tmp_path, {}, cluster_spec="livetest")
            assert result.returncode == 0, result.stderr
            assert "no clusters/livetest/values.yaml" in result.stdout, result.stdout
            assert "config/components.yaml defaults" in result.stdout
        finally:
            self._cleanup()

    def test_missing_values_file_is_refused_with_no_fallback(self, tmp_path):
        """No file for the spec is a named error, never a borrow of review's.

        This is the whole point of removing the fallback: an environment with no
        file of its own must fail loudly rather than come up behind review's
        routes and IP allowlist.
        """
        self._cleanup()
        result = _run_gateway_deploy(tmp_path, {}, cluster_spec="livetest")
        assert result.returncode != 0, result.stdout
        assert not (tmp_path / "helm-args.txt").exists(), (
            "helm ran for a spec with no values file — a fallback is back"
        )
        combined = result.stderr + result.stdout
        assert "no gateway values file for spec 'livetest'" in combined
        assert "no fallback to another environment's file" in combined
        assert "values-review.yaml" not in combined
