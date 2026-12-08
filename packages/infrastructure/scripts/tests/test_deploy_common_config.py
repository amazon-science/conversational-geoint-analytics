"""Tests for how _deploy-common.sh consumes config/deployments/<env>.yaml.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

This is the seam that makes one config file authoritative for a deploy: the
generator resolves the deployment config and `_deploy-common.sh` sources it, so
every deploy script inherits it. Three properties matter, and all three are
regressions waiting to happen:

1. A config alone must fully drive a deploy into a new region — that IS the
   feature.
2. An explicit env var must still override the file, because operators and CI
   both rely on that.
3. A DERIVED value must never go stale against an overridden input. Importing
   AWS_PARTITION from a config while the caller overrides AWS_DEFAULT_REGION
   produced exactly that bug: a GovCloud config with a commercial-region
   override left partition=aws-us-gov, which would emit every IAM role ARN in
   the wrong partition. Nothing downstream validates the pairing, so it would
   surface as opaque AccessDenied failures mid-deploy.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404
import tempfile
from pathlib import Path

import pytest

_INFRA_DIR = Path(__file__).resolve().parents[2]
_CLUSTERS = _INFRA_DIR / "clusters"
_DEPLOYMENTS = _INFRA_DIR / "config" / "deployments"
_DEPLOY_COMMON = _INFRA_DIR / "scripts" / "_deploy-common.sh"
_TEMPLATE = _CLUSTERS / "template"
_TEMPLATE_CONFIG = _DEPLOYMENTS / "template.yaml"

# Variables the deploy chain actually consumes downstream.
_PROBE = (
    "TARGET",
    "AWS_ACCOUNT",
    "AWS_DEFAULT_REGION",
    "AWS_PARTITION",
    "ECR_REGISTRY",
    # Proxy on/off — apply-cluster-config.sh gates the per-service ExternalSecret
    # apply+wait on this; a regressed export would hang the platform phase.
    "FANGORN_DB_PROXY_ENABLED",
    # The no-egress switch. This is the shell seam that carries
    # connectors.externalDataEnabled from the config to envsubst / helm --set;
    # if the export regresses, a no-egress deploy silently falls back to
    # external-on and connectors reach public hosts anyway.
    "FANGORN_CONNECTORS_EXTERNAL",
    # Workspace-scoped reader credentials → objectStorage.scopedCredentials via
    # envsubst. Off by default; must reach the deploy env so turning it on in
    # the config is not silently dropped.
    "FANGORN_STORAGE_SCOPED_CREDENTIALS",
    # The imported-network identifiers preflight probes against the account
    # (the CDK import path trusts them without a lookup). Present but empty for a
    # create-mode env, so the probe is a clean no-op there.
    "FANGORN_VPC_ID",
    # The synthesizer axis preflight's CDK-bootstrap probe gates on (cli-credentials
    # skips bootstrap). Must reach the deploy env so the probe reads the real axis.
    "FANGORN_SYNTHESIZER",
    # Region CA bundle secret → global.caBundle.secretName via envsubst. Empty for
    # an env with no deployment config (chart default: no CA injected).
    "FANGORN_CA_BUNDLE_SECRET",
    # The whole edge shape, as one JSON document. helm-deploy-gateway.sh turns it
    # into the gateway chart's TLS values and _preflight.sh validates it; if the
    # export regresses, a TLS-terminating edge falls back to the chart's no-TLS
    # default and serves only the plaintext port while looking healthy.
    "FANGORN_EDGE",
    # CDK_EXTRA_ARGS is what carries the topology to `cdk deploy`. Without it,
    # a provisioned/node-based/no-proxy config resolves green then deploys the
    # serverless defaults and fails at CloudFormation — so it must be populated
    # and must NOT carry environment/account/region (the scripts pass those
    # explicitly, and a duplicate would be ambiguous).
    "CDK_EXTRA_ARGS",
)


def _source_deploy_common(
    target: str, env: dict[str, str] | None = None
) -> dict[str, str]:
    """Source _deploy-common.sh and read back the resolved environment.

    Runs with a deliberately empty AWS environment so nothing leaks in from the
    developer's shell — the point is to prove the config is what drove the
    result. That includes the machine's own credentials: an instance role or a
    default profile would answer ``aws sts get-caller-identity`` with the
    machine's account, which the deploy prefers to the config's. So an ``aws``
    that always fails comes first on PATH.
    """
    probes = "\n".join(f'echo "{name}=${{{name}:-}}"' for name in _PROBE)
    script = f'source "{_DEPLOY_COMMON}"\n{probes}\n'

    with tempfile.TemporaryDirectory() as bindir:
        aws = Path(bindir) / "aws"
        aws.write_text("#!/usr/bin/env bash\nexit 1\n")
        aws.chmod(0o755)
        clean = {
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(Path.home()),
            "TARGET": target,
        }
        if env:
            clean.update(env)

        result = subprocess.run(  # nosec B607
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            env=clean,
            cwd=str(_INFRA_DIR),
        )
    parsed: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            if key in _PROBE:
                parsed[key] = value
    parsed["__returncode"] = str(result.returncode)
    parsed["__stderr"] = result.stderr
    return parsed


@pytest.fixture
def gov_env():
    """A scaffolded environment whose config names a GovCloud region.

    GovCloud is chosen deliberately: its partition differs from the default, so
    a stale partition is visible rather than coincidentally correct.
    """
    name = "pytest-gov-env"
    dst = _CLUSTERS / name
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(_TEMPLATE, dst)

    # The deployment config lives outside the overlay, named for the environment.
    config = _DEPLOYMENTS / f"{name}.yaml"
    config.write_text(
        _TEMPLATE_CONFIG
        .read_text()
        .replace("environment: CHANGE-ME", f"environment: {name}")
        .replace('# account: "123456789012"', 'account: "123456789012"')
        .replace("# region: us-east-1", "region: us-gov-west-1")
    )
    yield name
    shutil.rmtree(dst, ignore_errors=True)
    config.unlink(missing_ok=True)


class TestConfigDrivesDeploy:
    def test_config_alone_resolves_a_new_region(self, gov_env):
        # No AWS_* env at all: everything below came from the deployment config.
        resolved = _source_deploy_common(gov_env)
        assert resolved["AWS_DEFAULT_REGION"] == "us-gov-west-1"
        assert resolved["AWS_ACCOUNT"] == "123456789012"

    def test_partition_derives_from_the_config_region(self, gov_env):
        assert _source_deploy_common(gov_env)["AWS_PARTITION"] == "aws-us-gov"

    def test_ecr_registry_composes_from_config_values(self, gov_env):
        # Proves the config feeds the derived values, not just the raw ones.
        assert (
            _source_deploy_common(gov_env)["ECR_REGISTRY"]
            == "123456789012.dkr.ecr.us-gov-west-1.amazonaws.com"
        )

    def test_proxy_flag_reaches_the_deploy_environment(self, gov_env):
        # The template ships the default proxy topology, so the shell seam
        # apply-cluster-config.sh gates on must resolve to "true". (Topology like
        # cache/cert MODE is a CDK stack input and rides CDK_EXTRA_ARGS, not the
        # shell env-contract — asserted by test_cdk_extra_args_carries_the_topology.)
        resolved = _source_deploy_common(gov_env)
        assert resolved["FANGORN_DB_PROXY_ENABLED"] == "true"

    def test_connectors_flag_reaches_the_deploy_environment(self, gov_env):
        # The template ships externalDataEnabled: true, so the exported var must
        # be "true" — the value envsubst / helm --set consume. This pins the
        # config→env seam the no-egress switch rides on.
        resolved = _source_deploy_common(gov_env)
        assert resolved["FANGORN_CONNECTORS_EXTERNAL"] == "true"

    def test_scoped_credentials_flag_reaches_the_deploy_environment_off(self, gov_env):
        # The template ships no storage block, so the flag resolves to its
        # default — off — and envsubst renders scopedCredentials: false.
        resolved = _source_deploy_common(gov_env)
        assert resolved["FANGORN_STORAGE_SCOPED_CREDENTIALS"] == "false"

    def test_create_mode_exports_empty_vpc_id_for_the_preflight_probe(self, gov_env):
        # The template is create-mode, so there is no imported VPC to probe. The
        # var must still be exported (present) but empty, so preflight's
        # check_target_resources is a clean no-op rather than describing a bogus
        # id or erroring on an unset var.
        assert _source_deploy_common(gov_env)["FANGORN_VPC_ID"] == ""

    def test_no_egress_flag_propagates_when_config_disables_connectors(self, gov_env):
        # Flip the config to no-egress and confirm the exported var follows, so a
        # regression in the export can't silently leave connectors on.
        config = _DEPLOYMENTS / f"{gov_env}.yaml"
        config.write_text(
            config.read_text().replace(
                "externalDataEnabled: true", "externalDataEnabled: false"
            )
        )
        resolved = _source_deploy_common(gov_env)
        assert resolved["FANGORN_CONNECTORS_EXTERNAL"] == "false"

    def test_cdk_extra_args_carries_the_topology(self, gov_env):
        # The blocker fix: the config must reach `cdk deploy`. CDK_EXTRA_ARGS
        # is the channel; it must carry the mode keys.
        args = _source_deploy_common(gov_env)["CDK_EXTRA_ARGS"]
        assert "databaseMode=" in args
        assert "cacheMode=" in args
        assert "dbProxyEnabled=" in args

    def test_cdk_extra_args_excludes_env_account_region(self, gov_env):
        # The deploy scripts pass environment/account/region explicitly (which
        # honors an operator override). CDK_EXTRA_ARGS must NOT also carry them,
        # or a duplicate -c flag makes precedence ambiguous. A regression that
        # dropped the exclusion would show up here.
        args = _source_deploy_common(gov_env)["CDK_EXTRA_ARGS"]
        assert "-c 'environment=" not in args
        assert "-c 'account=" not in args
        assert "-c 'region=" not in args


class TestExplicitEnvWins:
    def test_region_override_beats_the_config(self, gov_env):
        resolved = _source_deploy_common(gov_env, {"AWS_DEFAULT_REGION": "eu-west-1"})
        assert resolved["AWS_DEFAULT_REGION"] == "eu-west-1"

    def test_overriding_the_region_re_derives_the_partition(self, gov_env):
        # THE REGRESSION. The config says us-gov-west-1 (aws-us-gov); the caller
        # overrides to a commercial region. The partition must follow the region
        # in effect, NOT stay on the config's value.
        resolved = _source_deploy_common(gov_env, {"AWS_DEFAULT_REGION": "eu-west-1"})
        assert resolved["AWS_PARTITION"] == "aws", (
            "partition went stale against an overridden region — every IAM "
            "role ARN would name the wrong partition"
        )

    def test_overriding_the_region_re_derives_the_registry(self, gov_env):
        resolved = _source_deploy_common(gov_env, {"AWS_DEFAULT_REGION": "eu-west-1"})
        assert "eu-west-1" in resolved["ECR_REGISTRY"]
        assert "us-gov-west-1" not in resolved["ECR_REGISTRY"]

    def test_an_explicit_partition_is_still_honoured(self, gov_env):
        # The escape hatch for a partition the region-based mapping doesn't know.
        resolved = _source_deploy_common(
            gov_env,
            {"AWS_DEFAULT_REGION": "eu-west-1", "AWS_PARTITION": "aws-iso-f"},
        )
        assert resolved["AWS_PARTITION"] == "aws-iso-f"

    def test_skip_flag_with_no_region_set_aborts(self, gov_env):
        resolved = _source_deploy_common(
            gov_env, {"FANGORN_SKIP_CONFIG": "true", "AWS_ACCOUNT": "999988887777"}
        )
        assert resolved["__returncode"] != "0"
        assert "AWS_DEFAULT_REGION" in resolved["__stderr"]

    def test_skip_flag_uses_the_region_the_caller_supplies(self, gov_env):
        resolved = _source_deploy_common(
            gov_env,
            {
                "FANGORN_SKIP_CONFIG": "true",
                "AWS_ACCOUNT": "999988887777",
                "AWS_DEFAULT_REGION": "eu-west-1",
            },
        )
        assert resolved["AWS_DEFAULT_REGION"] == "eu-west-1"


class TestFailureModes:
    def test_an_unresolvable_config_aborts_the_deploy(self, gov_env):
        # A config that names an unimplemented option must stop the deploy, not
        # proceed with something other than what it describes. The in-cluster
        # Postgres pod is still gated (it is a Helm/PVC change, not the CDK
        # topology work that landed), so it is a stable choice for this assertion
        # even as other options graduate to supported.
        config = _DEPLOYMENTS / f"{gov_env}.yaml"
        config.write_text(
            config.read_text().replace(
                "  mode: aurora-serverless", "  mode: in-cluster"
            )
        )

        resolved = _source_deploy_common(gov_env)
        assert resolved["__returncode"] != "0"
        assert "did not resolve" in resolved["__stderr"]
        # And it must say WHY in plain language (no ticket number, which would
        # be meaningless in a deployed environment).
        assert "in-cluster Postgres" in resolved["__stderr"]

    def test_an_environment_with_no_config_still_resolves(self):
        # The config seam is OPT-IN: an environment with no file must behave
        # exactly as it did before the seam existed, so adding it could not break
        # anything not yet converted.
        #
        # It needs its own clusters/ dir: _deploy-common maps a TARGET with no
        # overlay to CLUSTER_SPEC=review (that is how ephemeral review-mr-N envs
        # share review's overlay), which would pick up review's config instead.
        name = "pytest-no-config-env"
        overlay = _CLUSTERS / name
        overlay.mkdir(parents=True, exist_ok=True)
        try:
            assert not (_DEPLOYMENTS / f"{name}.yaml").exists()
            resolved = _source_deploy_common(
                name,
                {"AWS_ACCOUNT": "123456789012", "AWS_DEFAULT_REGION": "us-east-1"},
            )
            assert resolved["__returncode"] == "0"
            assert resolved["AWS_DEFAULT_REGION"] == "us-east-1"
            assert resolved["AWS_PARTITION"] == "aws"
            # No config → nothing to feed CDK, so the topology args stay empty
            # and the stacks keep their own defaults.
            assert resolved["CDK_EXTRA_ARGS"] == ""
        finally:
            shutil.rmtree(overlay, ignore_errors=True)

    def test_an_unscaffolded_target_inherits_the_review_config(self):
        # The flip side, pinned because it is load-bearing for MR pipelines: an
        # ephemeral review-mr-N target has no overlay of its own, so it maps to
        # CLUSTER_SPEC=review and must resolve review's config — not fail, and not
        # silently deploy with no topology.
        resolved = _source_deploy_common(
            "review-mr-9999",
            {"AWS_ACCOUNT": "123456789012", "AWS_DEFAULT_REGION": "us-east-1"},
        )
        assert resolved["__returncode"] == "0", resolved["__stderr"]
        assert "databaseMode=aurora-serverless" in resolved["CDK_EXTRA_ARGS"]
        # TARGET is NOT overwritten by the config's `environment`, so resource
        # names still carry the real environment.
        assert resolved["TARGET"] == "review-mr-9999"


class TestShippedEnvironmentConfigs:
    """The configs for the environments that ship in this repo.

    review and integ are deliberately near-identical: same profile, same
    inherited topology. Pinning that here means a change to one that is not
    mirrored in the other is visible, rather than silently diverging.
    """

    @pytest.mark.parametrize("env_name", ["review", "integ"])
    def test_the_shipped_config_resolves(self, env_name):
        assert (_DEPLOYMENTS / f"{env_name}.yaml").exists()
        resolved = _source_deploy_common(
            env_name,
            {"AWS_ACCOUNT": "123456789012", "AWS_DEFAULT_REGION": "us-east-1"},
        )
        assert resolved["__returncode"] == "0", resolved["__stderr"]
        # The config reaches CDK — without this the topology would silently fall
        # back to the stack defaults.
        assert "-c" in resolved["CDK_EXTRA_ARGS"]

    @pytest.mark.parametrize("env_name", ["review", "integ"])
    def test_the_shipped_config_keeps_the_managed_aws_topology(self, env_name):
        # Both run the shipped default topology. If a default drifts, the
        # environment that gates CI changes shape without anyone asking.
        resolved = _source_deploy_common(
            env_name,
            {"AWS_ACCOUNT": "123456789012", "AWS_DEFAULT_REGION": "us-east-1"},
        )
        args = resolved["CDK_EXTRA_ARGS"]
        for expected in (
            "databaseMode=aurora-serverless",
            "dbProxyEnabled=true",
            "cacheMode=serverless",
            "networkMode=create",
            "authProvider=cognito",
        ):
            assert expected in args, f"{env_name}: expected {expected} in {args}"
        assert resolved["FANGORN_DB_PROXY_ENABLED"] == "true"

    def test_review_and_integ_differ_only_in_their_edge(self):
        # The whole point of the two files being near-empty: the ONLY topology
        # difference is the edge — integ terminates TLS on the load balancer with
        # a certificate issued in its zone, review terminates nothing.
        env = {"AWS_ACCOUNT": "123456789012", "AWS_DEFAULT_REGION": "us-east-1"}
        review = _source_deploy_common("review", env)["CDK_EXTRA_ARGS"]
        integ = _source_deploy_common("integ", env)["CDK_EXTRA_ARGS"]

        def topology(args: str) -> set[str]:
            # The generator shell-quotes each value, so strip the quotes before
            # comparing (otherwise every entry is "'key=value'").
            return {
                a
                for a in (tok.strip("'") for tok in args.split())
                if a != "-c"
                and not a.startswith((
                    "domainName=",
                    "hostedZoneId=",
                    "edgeTls=",
                    "edgeSourceRanges=",
                    "edgeTlsPolicy=",
                ))
            }

        assert topology(review) == topology(integ), (
            f"review and integ topology diverged:\n"
            f"  review only: {sorted(topology(review) - topology(integ))}\n"
            f"  integ only:  {sorted(topology(integ) - topology(review))}"
        )
        assert "edgeTls=none" in review
        assert "edgeTls=nlb" in integ
        assert "edgeSourceRanges=3.13.153.44/32" in review
        assert "edgeSourceRanges=" not in integ
        assert "edgeTlsPolicy=ELBSecurityPolicy" in integ
        assert "edgeTlsPolicy=" not in review

    def test_the_edge_shape_reaches_the_deploy_scripts(self):
        # FANGORN_EDGE is what helm-deploy-gateway.sh and _preflight.sh read; if
        # it does not reach the environment, a TLS-terminating edge silently comes
        # up HTTP-only on the plaintext port.
        env = {"AWS_ACCOUNT": "123456789012", "AWS_DEFAULT_REGION": "us-east-1"}
        integ = json.loads(_source_deploy_common("integ", env)["FANGORN_EDGE"])
        assert integ["termination"] == "nlb"
        assert integ["port"] == 443
        assert integ["hostname"] == "fangorn-integ.example.com"
        assert integ["certificateSource"] == "acm-issued"
        assert integ["tlsPolicy"] == "ELBSecurityPolicy-TLS13-1-2-2021-06"

        review = json.loads(_source_deploy_common("review", env)["FANGORN_EDGE"])
        assert review["termination"] == "none"
        assert review["port"] == 3000
        # No sentinel: an unset field is an empty string, not the word "none".
        assert review["hostname"] == ""
        assert review["tlsSecretName"] == ""


class TestClusterSpecResolution:
    """Which config a TARGET deploys with.

    TARGET is the environment's identity (every resource is named after it);
    CLUSTER_SPEC is which config describes it. This used to default to `review`
    for any unrecognised TARGET, so a typo — or a target used before
    `make new-env` — silently built a real environment from review's config under
    its own resource names, with no warning. Now only the review fleet, which
    deliberately shares one config, resolves by name.
    """

    def _spec(self, target: str, env: dict[str, str] | None = None):
        script = f'source "{_DEPLOY_COMMON}"\necho "SPEC=$CLUSTER_SPEC"\n'
        clean = {
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(Path.home()),
            "TARGET": target,
            "AWS_ACCOUNT": "123456789012",
            "AWS_DEFAULT_REGION": "us-east-1",
            **(env or {}),
        }
        r = subprocess.run(  # nosec B607
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            env=clean,
            cwd=str(_INFRA_DIR),
        )
        spec = next(
            (
                ln.partition("=")[2]
                for ln in r.stdout.splitlines()
                if ln.startswith("SPEC=")
            ),
            None,
        )
        return r.returncode, spec, r.stderr

    def test_an_environment_that_owns_its_config_maps_to_itself(self):
        rc, spec, _ = self._spec("integ")
        assert rc == 0
        assert spec == "integ"

    @pytest.mark.parametrize("target", ["review1", "review12", "review-mr-4242"])
    def test_a_review_slot_resolves_the_shared_review_config(self, target):
        # Load-bearing for MR pipelines: the review fleet has no per-slot config.
        rc, spec, err = self._spec(target)
        assert rc == 0, err
        assert spec == "review"

    def test_an_unknown_target_is_refused_instead_of_defaulting(self):
        rc, _, err = self._spec("intge")  # typo for "integ"
        assert rc != 0
        assert "no config for TARGET='intge'" in err
        # The message must give the two ways forward and list what IS available,
        # so the typo is visible next to the real name.
        assert "make new-env" in err
        assert "integ" in err
        assert "CLUSTER_SPEC=" in err

    def test_an_explicit_cluster_spec_is_always_honoured(self):
        # The documented escape hatch: deploy TARGET=x with another env's config
        # on purpose, by saying so.
        rc, spec, err = self._spec("intge", {"CLUSTER_SPEC": "integ"})
        assert rc == 0, err
        assert spec == "integ"
