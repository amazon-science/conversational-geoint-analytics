"""Tests for the target-probing preflight checks in _preflight.sh.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

What this pins: the probes preflight runs to catch a broken config BEFORE any
resource is created. Most make read-only AWS calls; `check_helm_render` makes
none at all — it renders the charts —

  - check_target_resources: the imported VPC must exist and hold the declared
    network.cidr, and an imported cert ARN must resolve. Create-mode (empty
    contract) must be a clean no-op.
  - check_imported_subnets: the imported subnets must exist, belong to the
    declared VPC, and give the WORKLOAD tier >=2 AZs (all hard-fail); low free
    IPs warn. It caches the description for the check below.
  - check_load_balancer_placement: the edge subnets must be the right KIND for
    the scheme the EDGE DOCUMENT declares (public for internet-facing, private for
    internal), and its pinned private addresses must cover every edge subnet and
    sit inside their CIDRs. It also prints what the deploy will create.
  - check_bedrock_model: the configured model must be listed in-region; an
    inference-profile id (us./eu./apac. prefix) maps to its base model for the
    lookup. Advisory — warns, never fails.
  - check_cdk_bootstrap: warns when CDKToolkit is absent, UNLESS the synthesizer
    is cli-credentials (which never assumes the bootstrap roles). Advisory.
  - check_helm_render: renders the environment's charts and asserts the
    deploy-blocking invariants in helm/render_invariants.py — BLOCKING when it
    runs, an advisory skip only when its inputs do not exist yet. The invariants
    themselves are proved in packages/infrastructure/helm/tests/; what is pinned
    here is the wiring, which is the part that can silently stop running.
  - check_edge_tls: the declared edge must be internally consistent, and the
    effective shape (termination point, port, certificate source) must be
    reported so an operator can eyeball it. Blocking.
  - check_edge_tls_secret: when the Envoy proxy terminates, the named secret must
    exist in the gateway namespace, be kubernetes.io/tls, and hold both halves of
    the keypair. Blocking — but a no-op before the namespace exists, since that is
    the deploy the check would otherwise block.

_preflight.sh is pure function definitions, so the test sources it, sets the
PREFLIGHT_* state the orchestrator would have populated, stubs aws/jq on PATH,
and calls one function at a time — asserting the pass/fail/warn decision and the
named remediation, not a real AWS call. Every other deploy-script surface this
MR touches has a sibling test; this is that test for the probes.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_PREFLIGHT = Path(__file__).resolve().parents[1] / "_preflight.sh"


def _run(
    tmp_path: Path,
    func: str,
    *,
    contract: str = "",
    account: str = "123456789012",
    region: str = "us-west-2",
    aws_script: str = "exit 0\n",
    kubectl_script: str = "exit 1\n",
    real_jq: bool = True,
) -> tuple[int, str, str]:
    """Source _preflight.sh, set PREFLIGHT_* state, stub `aws`, call `func`.

    Returns (exit_code, stdout, stderr). `aws_script` / `kubectl_script` are the
    bodies of the respective stubs (they receive the real argv in $@). `contract`
    is the value of PREFLIGHT_ENV_CONTRACT (KEY='value' lines the probes parse via
    _contract_value). kubectl is ALWAYS stubbed — its default here is "nothing
    found", so a test can never reach a real cluster.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "aws").write_text(f"#!/usr/bin/env bash\n{aws_script}")
    (bindir / "aws").chmod(0o755)
    (bindir / "kubectl").write_text(f"#!/usr/bin/env bash\n{kubectl_script}")
    (bindir / "kubectl").chmod(0o755)
    # jq is genuinely needed for the AZ/free-IP arithmetic; fall back to the real
    # one on PATH. Only stub it out if a test wants to (real_jq=False → noop).
    if not real_jq:
        (bindir / "jq").write_text("#!/usr/bin/env bash\necho 0\n")
        (bindir / "jq").chmod(0o755)

    driver = (
        f"set -uo pipefail\n"
        f'source "{_PREFLIGHT}"\n'
        f"export PREFLIGHT_ENV_CONTRACT={_q(contract)}\n"
        f"export PREFLIGHT_RESOLVED_ACCOUNT={_q(account)}\n"
        f"export AWS_DEFAULT_REGION={_q(region)}\n"
        f"{func}\n"
    )
    result = subprocess.run(  # nosec B607
        ["bash", "-c", driver],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(Path.home()),
        },
    )
    return result.returncode, result.stdout, result.stderr


def _q(s: str) -> str:
    """Single-quote a value for the bash driver."""
    return "'" + s.replace("'", "'\\''") + "'"


def _contract(**kv: str) -> str:
    """Build a PREFLIGHT_ENV_CONTRACT blob (KEY='value' lines, as the generator emits)."""
    return "\n".join(f"{k}='{v}'" for k, v in kv.items())


# --- aws stubs (bodies dispatch on the aws sub-command) ---------------------


def _subnets(*rows: tuple[str, str, str, int], vpc: str = "vpc-1") -> str:
    """A describe-subnets stub payload: (id, az, cidr, free-ips) per subnet."""
    import json

    return json.dumps([
        {"id": sid, "vpc": vpc, "az": az, "cidr": cidr, "ips": ips}
        for sid, az, cidr, ips in rows
    ])


# Two private subnets in distinct AZs, plus one public — the shape of a usable
# imported VPC. subnet-3 is the public one (see _ROUTES_WITH_IGW below).
_HEALTHY_SUBNETS = _subnets(
    ("subnet-1", "us-west-2a", "10.0.1.0/24", 250),
    ("subnet-2", "us-west-2b", "10.0.2.0/24", 250),
    ("subnet-3", "us-west-2a", "10.0.3.0/24", 250),
)

# subnet-3 sits behind an internet gateway (public); subnet-1/2 behind a NAT
# (private); the main table has no IGW route.
_ROUTES_WITH_IGW = (
    '[{"explicit":["subnet-3"],"main":null,"gateways":["igw-123","local"]},'
    '{"explicit":["subnet-1","subnet-2"],"main":null,"gateways":["nat-abc","local"]},'
    '{"explicit":[],"main":true,"gateways":["local"]}]'
)

# Nothing has an internet gateway — every subnet is private.
_ROUTES_NO_IGW = '[{"explicit":[],"main":true,"gateways":["local"]}]'

# No interface holds anything in the edge subnets — the declared addresses are
# free, so the load balancer can claim them.
_ENIS_NONE = "[]"

# Our own load balancer already holds the declared addresses. That is the steady
# state after a deploy, not a conflict.
_ENIS_OUR_LB = (
    '[{"id":"eni-lb1","type":"network_load_balancer",'
    '"description":"ELB net/k8s-fangorn-envoy/abc","ips":["10.0.1.20","10.0.2.20"]}]'
)

# A pod interface has taken one of the declared addresses. Recreating the load
# balancer would fail and the handed-out allowlist would be stale.
_ENIS_POD_CONFLICT = (
    '[{"id":"eni-pod9","type":"interface",'
    '"description":"aws-K8S-i-0abc","ips":["10.0.2.20"]}]'
)

# A DIFFERENT load balancer — a network LB, but not ours — holds a declared
# address. It must be reported: excusing every network_load_balancer (or any
# "ELB net/") would hide exactly the conflict the operator most needs named.
_ENIS_FOREIGN_LB = (
    '[{"id":"eni-lbX","type":"network_load_balancer",'
    '"description":"ELB net/k8s-other-app/zzz","ips":["10.0.2.20"]}]'
)


def _aws_stub(
    subnets: str = _HEALTHY_SUBNETS,
    routes: str = _ROUTES_WITH_IGW,
    enis: str = _ENIS_NONE,
    vpc_cidrs: str = "10.0.0.0/16",
) -> str:
    """An `aws` stub where everything exists, with the given subnet/route/ENI data."""
    return f"""
case "$1 $2" in
  "ec2 describe-vpcs") printf '%s\\n' '{vpc_cidrs}' ;;
  "ec2 describe-subnets") echo '{subnets}' ;;
  "ec2 describe-route-tables") echo '{routes}' ;;
  "ec2 describe-network-interfaces") echo '{enis}' ;;
  "acm describe-certificate") exit 0 ;;
  "bedrock list-foundation-models") echo "anthropic.claude-sonnet-4-5-20250929-v1:0" ;;
  "cloudformation describe-stacks") echo "CREATE_COMPLETE" ;;
  *) exit 0 ;;
esac
exit 0
"""


# The placement check reads two cached values rather than fetching them twice, so
# the driver reproduces preflight_check's own order: the edge document
# (check_edge_tls) and the subnet description (check_imported_subnets).
_SUBNETS_THEN_PLACEMENT = (
    "check_edge_tls >/dev/null 2>&1; "
    "check_imported_subnets >/dev/null 2>&1; "
    "check_load_balancer_placement"
)


class TestTargetResources:
    def test_create_mode_empty_contract_is_a_noop(self, tmp_path):
        # No imported VPC (create mode) → the whole probe block is skipped and
        # passes without calling aws.
        rc, out, err = _run(
            tmp_path,
            "check_target_resources",
            contract=_contract(FANGORN_VPC_ID="", FANGORN_CERTIFICATE_ARN=""),
            aws_script='echo "aws SHOULD NOT BE CALLED" >&2; exit 1\n',
        )
        assert rc == 0, err
        assert "SHOULD NOT BE CALLED" not in err

    def test_missing_vpc_hard_fails_with_named_fix(self, tmp_path):
        aws = r"""
case "$1 $2" in
  "ec2 describe-vpcs") exit 254 ;;
  *) exit 0 ;;
esac
"""
        rc, out, err = _run(
            tmp_path,
            "check_target_resources",
            contract=_contract(
                FANGORN_VPC_ID="vpc-000missing",
                FANGORN_CERTIFICATE_ARN="",
            ),
            aws_script=aws,
        )
        assert rc != 0
        assert "vpc-000missing" in err
        assert "network.vpcId" in err

    def test_all_ok_passes(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_target_resources",
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_VPC_CIDR="10.0.0.0/16",
                FANGORN_CERTIFICATE_ARN="arn:aws:acm:us-west-2:1:certificate/abc",
            ),
            aws_script=_aws_stub(),
        )
        assert rc == 0, err
        assert "imported VPC exists" in out
        assert "imported VPC holds network.cidr: 10.0.0.0/16" in out
        assert "certificate ARN resolves" in out

    def test_a_secondary_cidr_association_satisfies_the_check(
        self, tmp_path: Path
    ) -> None:
        rc, out, err = _run(
            tmp_path,
            "check_target_resources",
            contract=_contract(
                FANGORN_VPC_ID="vpc-1", FANGORN_VPC_CIDR="100.64.0.0/16"
            ),
            aws_script=_aws_stub(vpc_cidrs="10.0.0.0/16\t100.64.0.0/16"),
        )
        assert rc == 0, err
        assert "holds network.cidr: 100.64.0.0/16" in out

    def test_a_cidr_the_imported_vpc_does_not_hold_fails_naming_the_field(
        self, tmp_path: Path
    ) -> None:
        """The database proxy and the cache admit pods from network.cidr: a range
        the VPC does not hold leaves both unreachable while the deploy reports
        healthy."""
        rc, out, err = _run(
            tmp_path,
            "check_target_resources",
            contract=_contract(FANGORN_VPC_ID="vpc-1", FANGORN_VPC_CIDR="10.0.0.0/16"),
            aws_script=_aws_stub(vpc_cidrs="172.31.0.0/16"),
        )
        assert rc != 0
        assert "does not hold network.cidr 10.0.0.0/16" in err
        assert "172.31.0.0/16" in err

    def test_a_contract_without_a_cidr_fails(self, tmp_path: Path) -> None:
        rc, out, err = _run(
            tmp_path,
            "check_target_resources",
            contract=_contract(FANGORN_VPC_ID="vpc-1"),
            aws_script=_aws_stub(),
        )
        assert rc != 0
        assert "FANGORN_VPC_CIDR" in err

    def test_missing_cert_fails(self, tmp_path):
        aws = r"""
case "$1 $2" in
  "acm describe-certificate") exit 254 ;;
  "ec2 describe-vpcs") echo 10.0.0.0/16 ;;
  *) exit 0 ;;
esac
"""
        rc, out, err = _run(
            tmp_path,
            "check_target_resources",
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_VPC_CIDR="10.0.0.0/16",
                FANGORN_CERTIFICATE_ARN="arn:aws:acm:us-west-2:1:certificate/gone",
            ),
            aws_script=aws,
        )
        assert rc != 0
        assert "certificate ARN not found" in err


class TestImportedSubnets:
    """The imported subnet ids ARE the placement — CDK looks nothing up."""

    def test_create_mode_is_a_noop(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_imported_subnets",
            contract=_contract(FANGORN_VPC_ID=""),
            aws_script='echo "aws SHOULD NOT BE CALLED" >&2; exit 1\n',
        )
        assert rc == 0, err
        assert "SHOULD NOT BE CALLED" not in err

    def test_no_private_subnets_fails_naming_what_they_are_for(self, tmp_path):
        # The deploy-breaking case: an empty list becomes an empty ElastiCache
        # subnet group. The remediation has to say what the subnets are FOR.
        rc, out, err = _run(
            tmp_path,
            "check_imported_subnets",
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="",
                FANGORN_PUBLIC_SUBNET_IDS="subnet-3",
            ),
            aws_script=_aws_stub(),
        )
        assert rc != 0
        assert "network.privateSubnetIds" in err
        assert "cache" in err and "database" in err

    def test_missing_subnet_fails(self, tmp_path):
        aws = r"""
case "$1 $2" in
  "ec2 describe-subnets") exit 254 ;;
  *) exit 0 ;;
esac
"""
        rc, out, err = _run(
            tmp_path,
            "check_imported_subnets",
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-gone",
                FANGORN_PUBLIC_SUBNET_IDS="",
            ),
            aws_script=aws,
        )
        assert rc != 0
        assert "not found" in err
        assert "network.privateSubnetIds" in err

    def test_subnet_in_another_vpc_fails(self, tmp_path):
        # The ids resolve, so nothing complains — until a security group from one
        # VPC meets a subnet in another and the deploy stops.
        subnets = _subnets(
            ("subnet-1", "us-west-2a", "10.0.1.0/24", 250),
            ("subnet-2", "us-west-2b", "10.0.2.0/24", 250),
        )
        rc, out, err = _run(
            tmp_path,
            "check_imported_subnets",
            contract=_contract(
                FANGORN_VPC_ID="vpc-other",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
            ),
            aws_script=_aws_stub(subnets=subnets),
        )
        assert rc != 0
        assert "not in vpc-other" in err
        assert "subnet-1(in vpc-1)" in err

    def test_workload_tier_in_one_az_fails_even_when_a_public_subnet_differs(
        self, tmp_path
    ):
        # The AZ requirement belongs to the WORKLOAD tier: the cache and database
        # subnet groups live there. A public subnet in a second zone does not
        # satisfy it, which a check over all subnets combined would have missed.
        subnets = _subnets(
            ("subnet-1", "us-west-2a", "10.0.1.0/24", 250),
            ("subnet-2", "us-west-2a", "10.0.2.0/24", 250),
            ("subnet-3", "us-west-2b", "10.0.3.0/24", 250),
        )
        rc, out, err = _run(
            tmp_path,
            "check_imported_subnets",
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="subnet-3",
            ),
            aws_script=_aws_stub(subnets=subnets),
        )
        assert rc != 0
        assert "workload subnets span only 1 availability zone" in err
        assert "network.privateSubnetIds" in err

    def test_low_free_ips_warns_but_passes(self, tmp_path):
        subnets = _subnets(
            ("subnet-1", "us-west-2a", "10.0.1.0/24", 3),
            ("subnet-2", "us-west-2b", "10.0.2.0/24", 250),
        )
        rc, out, err = _run(
            tmp_path,
            "check_imported_subnets",
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
            ),
            aws_script=_aws_stub(subnets=subnets),
        )
        assert rc == 0, err  # low IPs is a warning, not a failure
        assert "free IP" in err

    def test_healthy_import_passes(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_imported_subnets",
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="subnet-3",
            ),
            aws_script=_aws_stub(),
        )
        assert rc == 0, err
        assert "imported subnets exist (3 in us-west-2)" in out
        assert "workload subnets span 2 availability zones" in out


class TestLoadBalancerPlacement:
    """The edge subnets must suit the scheme, and pinned addresses must fit."""

    def test_noop_without_a_cached_subnet_description(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_load_balancer_placement",
            contract=_contract(FANGORN_VPC_ID="vpc-1"),
            aws_script='echo "aws SHOULD NOT BE CALLED" >&2; exit 1\n',
        )
        assert rc == 0, err
        assert out.strip() == ""

    def test_created_vpc_with_pinned_addresses_announces_the_skip(self, tmp_path):
        # network.mode: create — the subnets don't exist until deploy, so there is
        # nothing to probe. An unverified pin must not read as a verified one, so
        # the skip announces itself.
        rc, out, err = _run(
            tmp_path,
            "check_edge_tls >/dev/null 2>&1; check_load_balancer_placement",
            contract=_edge_contract(
                scheme="internal", privateIps=["10.0.1.20", "10.0.2.20"]
            ),
            aws_script='echo "aws SHOULD NOT BE CALLED" >&2; exit 1\n',
        )
        assert rc == 0, err
        assert "edge.privateIps not verified" in err
        assert "SHOULD NOT BE CALLED" not in err

    def test_created_vpc_without_pinned_addresses_is_quiet(self, tmp_path):
        # Nothing pinned, so nothing to warn about — the skip stays silent.
        rc, out, err = _run(
            tmp_path,
            "check_edge_tls >/dev/null 2>&1; check_load_balancer_placement",
            contract=_edge_contract(scheme="internal", privateIps=[]),
        )
        assert rc == 0, err
        assert "not verified" not in err

    def test_internet_facing_over_public_subnets_passes(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="subnet-3",
                FANGORN_EDGE=_edge_shape(scheme="internet-facing"),
            ),
            aws_script=_aws_stub(),
        )
        assert rc == 0, err
        assert "edge subnets are public" in out
        assert "will create 1 Elastic IP(s)" in out

    def test_internet_facing_over_subnets_with_no_gateway_fails(self, tmp_path):
        # A subnet with no internet-gateway route cannot host an internet-facing
        # load balancer; it is created and never becomes ready.
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="subnet-3",
                FANGORN_EDGE=_edge_shape(scheme="internet-facing"),
            ),
            aws_script=_aws_stub(routes=_ROUTES_NO_IGW),
        )
        assert rc != 0
        assert "needs public subnets" in err
        assert "subnet-3(private)" in err

    def test_internet_facing_with_no_public_subnets_fails(self, tmp_path):
        # Must fail here: the environment would otherwise get no stable
        # addresses, and nothing later reports their absence.
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(scheme="internet-facing"),
            ),
            aws_script=_aws_stub(),
        )
        assert rc != 0
        assert "no public subnets to use" in err
        assert "network.publicSubnetIds" in err

    def test_internal_over_private_subnets_passes(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(scheme="internal"),
            ),
            aws_script=_aws_stub(),
        )
        assert rc == 0, err
        assert "edge subnets are private" in out
        assert "addresses it chooses" in out

    def test_internal_over_public_subnets_fails(self, tmp_path):
        # The mirror of the internet-facing check: an internal load balancer must
        # not be placed in a subnet that routes to an internet gateway.
        subnets = _subnets(
            ("subnet-3", "us-west-2a", "10.0.3.0/24", 250),
            ("subnet-4", "us-west-2b", "10.0.4.0/24", 250),
        )
        routes = (
            '[{"explicit":["subnet-3","subnet-4"],"main":null,'
            '"gateways":["igw-123","local"]}]'
        )
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-3,subnet-4",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(scheme="internal"),
            ),
            aws_script=_aws_stub(subnets=subnets, routes=routes),
        )
        assert rc != 0
        assert "needs private subnets" in err

    def test_pinned_addresses_inside_their_subnets_pass(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(
                    scheme="internal", privateIps=["10.0.1.20", "10.0.2.20"]
                ),
            ),
            aws_script=_aws_stub(),
        )
        assert rc == 0, err
        assert "pinned load balancer addresses sit inside" in out
        assert "pinned to 10.0.1.20,10.0.2.20" in out
        assert "declared addresses are free" in out

    def test_pinned_address_outside_every_subnet_fails(self, tmp_path):
        # Only a live deploy would otherwise catch this: the load balancer is
        # created and never gets an address.
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(
                    scheme="internal", privateIps=["10.0.1.20", "192.168.5.5"]
                ),
            ),
            aws_script=_aws_stub(),
        )
        assert rc != 0
        assert "outside every imported subnet: 192.168.5.5" in err

    def test_too_few_pinned_addresses_fails(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(scheme="internal", privateIps=["10.0.1.20"]),
            ),
            aws_script=_aws_stub(),
        )
        assert rc != 0
        assert "1 address(es) for 2 edge subnet(s)" in err

    def test_address_already_held_by_our_own_load_balancer_passes(self, tmp_path):
        # The steady state after any deploy. Treating it as a conflict would make
        # every redeploy of a working environment fail preflight.
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(
                    scheme="internal", privateIps=["10.0.1.20", "10.0.2.20"]
                ),
            ),
            aws_script=_aws_stub(enis=_ENIS_OUR_LB),
        )
        assert rc == 0, err
        assert "already held by our own load balancer" in out

    def test_address_taken_by_another_interface_fails(self, tmp_path):
        # Nothing reserves a declared address, so a pod interface can take one
        # while the load balancer is absent. Recreating it then fails, and the
        # allowlist handed to another team is already stale — the exact outcome
        # declaring the addresses is meant to prevent.
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(
                    scheme="internal", privateIps=["10.0.1.20", "10.0.2.20"]
                ),
            ),
            aws_script=_aws_stub(enis=_ENIS_POD_CONFLICT),
        )
        assert rc != 0
        # Must name the conflicting interface, not just the address.
        assert "10.0.2.20(eni-pod9" in err
        assert "dedicated to the load balancer" in err

    def test_address_held_by_an_unrelated_load_balancer_fails(self, tmp_path):
        # "ours" is our load balancer, not any load balancer. A foreign NLB
        # holding a declared address is a real conflict — the deploy would then
        # fail claiming the address, and this is where to name which one holds it.
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(
                    scheme="internal", privateIps=["10.0.1.20", "10.0.2.20"]
                ),
            ),
            aws_script=_aws_stub(enis=_ENIS_FOREIGN_LB),
        )
        assert rc != 0
        assert "10.0.2.20(eni-lbX" in err

    def test_unreadable_interfaces_warn_but_do_not_block(self, tmp_path):
        # Listing interfaces needs a permission the rest of the probe does not.
        aws = f"""
case "$1 $2" in
  "ec2 describe-subnets") echo '{_HEALTHY_SUBNETS}' ;;
  "ec2 describe-route-tables") echo '{_ROUTES_WITH_IGW}' ;;
  "ec2 describe-network-interfaces") exit 254 ;;
  *) exit 0 ;;
esac
"""
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(
                    scheme="internal", privateIps=["10.0.1.20", "10.0.2.20"]
                ),
            ),
            aws_script=aws,
        )
        assert rc == 0, err
        assert "address availability unverified" in err

    def test_availability_is_not_probed_without_declared_addresses(self, tmp_path):
        # An internal load balancer that picks its own addresses has nothing to
        # verify, so the extra call must not happen.
        aws = f"""
case "$1 $2" in
  "ec2 describe-subnets") echo '{_HEALTHY_SUBNETS}' ;;
  "ec2 describe-route-tables") echo '{_ROUTES_WITH_IGW}' ;;
  "ec2 describe-network-interfaces")
    echo "SHOULD NOT BE CALLED" >&2; exit 1 ;;
  *) exit 0 ;;
esac
"""
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="",
                FANGORN_EDGE=_edge_shape(scheme="internal"),
            ),
            aws_script=aws,
        )
        assert rc == 0, err
        assert "SHOULD NOT BE CALLED" not in err

    def test_unreadable_route_tables_warn_but_do_not_block(self, tmp_path):
        # Route tables need a permission the rest of the probe does not. Losing
        # the kind check should not stop a deploy that is otherwise fine.
        aws = f"""
case "$1 $2" in
  "ec2 describe-subnets") echo '{_HEALTHY_SUBNETS}' ;;
  "ec2 describe-route-tables") exit 254 ;;
  *) exit 0 ;;
esac
"""
        rc, out, err = _run(
            tmp_path,
            _SUBNETS_THEN_PLACEMENT,
            contract=_contract(
                FANGORN_VPC_ID="vpc-1",
                FANGORN_PRIVATE_SUBNET_IDS="subnet-1,subnet-2",
                FANGORN_PUBLIC_SUBNET_IDS="subnet-3",
                FANGORN_EDGE=_edge_shape(scheme="internet-facing"),
            ),
            aws_script=aws,
        )
        assert rc == 0, err
        assert "subnet kind unverified" in err


class TestBedrockModel:
    def test_inference_profile_prefix_is_stripped_for_lookup(self, tmp_path):
        # The configured id is a us. cross-region profile; the catalogue lists the
        # BASE model. The probe must strip us./eu./apac. before matching.
        aws = r"""
case "$1 $2" in
  "bedrock list-foundation-models") echo "anthropic.claude-sonnet-4-5-20250929-v1:0" ;;
  *) exit 0 ;;
esac
"""
        rc, out, err = _run(
            tmp_path,
            "check_bedrock_model",
            contract=_contract(
                FANGORN_MODEL_ID="us.anthropic.claude-sonnet-4-5-20250929-v1:0"
            ),
            aws_script=aws,
        )
        assert rc == 0, err
        assert "Bedrock model available" in out

    def test_unlisted_model_warns_but_does_not_fail(self, tmp_path):
        aws = r"""
case "$1 $2" in
  "bedrock list-foundation-models") echo "" ;;
  *) exit 0 ;;
esac
"""
        rc, out, err = _run(
            tmp_path,
            "check_bedrock_model",
            contract=_contract(FANGORN_MODEL_ID="anthropic.claude-nonexistent-v9:0"),
            aws_script=aws,
        )
        assert rc == 0, err  # advisory — warn only
        assert "not listed" in err


class TestCdkBootstrap:
    def test_present_bootstrap_passes(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_cdk_bootstrap",
            contract=_contract(FANGORN_SYNTHESIZER="default"),
            aws_script='echo "CREATE_COMPLETE"\n',
        )
        assert rc == 0, err
        assert "CDK bootstrap present" in out

    def test_missing_bootstrap_warns(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_cdk_bootstrap",
            contract=_contract(FANGORN_SYNTHESIZER="default"),
            aws_script="exit 1\n",  # describe-stacks fails → no stack
        )
        assert rc == 0, err  # advisory
        assert "not bootstrapped" in err

    def test_cli_credentials_skips_the_check(self, tmp_path):
        # The fix: gate on the synthesizer, not the profile. This pins the exact
        # case the review flagged — a managed-aws PROFILE with the synthesizer
        # overridden to cli-credentials. The old profile-based gate would NOT skip
        # here (profile != self-contained) and would spuriously warn; the correct
        # synthesizer-based gate skips WITHOUT calling aws. Setting both fields so
        # a regression back to the profile axis fails this test.
        rc, out, err = _run(
            tmp_path,
            "check_cdk_bootstrap",
            contract=_contract(
                FANGORN_PROFILE="managed-aws",
                FANGORN_SYNTHESIZER="cli-credentials",
            ),
            aws_script="exit 1\n",  # no CDKToolkit — proves the skip, not the probe
        )
        assert rc == 0, err
        # Skipped => NOTHING emitted (no ✓, no ⚠). The profile-based gate would
        # NOT skip a managed-aws env, so it would emit the "not bootstrapped"
        # warning to stderr here — assert both streams are silent to catch that.
        assert out.strip() == ""
        assert err.strip() == ""

    def test_self_contained_profile_forced_to_default_still_checks(self, tmp_path):
        # The other half of the review's point: a self-contained PROFILE overridden
        # back to synthesizer:default DOES need bootstrap, so the probe must NOT
        # skip — it must run and warn. The old profile-based gate skipped this
        # (profile == self-contained) and hid the exact failure the probe preempts.
        rc, out, err = _run(
            tmp_path,
            "check_cdk_bootstrap",
            contract=_contract(
                FANGORN_PROFILE="self-contained",
                FANGORN_SYNTHESIZER="default",
            ),
            aws_script="exit 1\n",  # no CDKToolkit stack
        )
        assert rc == 0, err  # advisory
        assert "not bootstrapped" in err


# --- edge TLS ---------------------------------------------------------------

_SECRET = "fangorn-edge-tls"  # pragma: allowlist secret


def _edge_shape(**fields: object) -> str:
    """One edge document, as the resolver serialises it.

    Carries the load-balancer placement (`scheme`, `privateIps`) alongside the TLS
    fields, because it is one contract: check_load_balancer_placement reads the
    scheme and the addresses from here, not from variables of their own.
    """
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
    }
    shape.update(fields)
    return json.dumps(shape)


def _edge_contract(**fields: object) -> str:
    """A PREFLIGHT_ENV_CONTRACT carrying one edge document, as the generator emits."""
    return _contract(FANGORN_EDGE=_edge_shape(**fields))


def _kubectl_secret(
    *, namespace_exists: bool = True, secret: dict | None = None
) -> str:
    """A kubectl stub answering `get namespace` and `get secret -o json`."""
    ns = "exit 0" if namespace_exists else "exit 1"
    get_secret = (
        "exit 1" if secret is None else f"cat <<'EOF'\n{json.dumps(secret)}\nEOF"
    )
    return (
        'if [[ "$1" == "get" && "$2" == "namespace" ]]; then\n'
        f"  {ns}\n"
        "fi\n"
        'if [[ "$1" == "get" && "$2" == "secret" ]]; then\n'
        f"  {get_secret}\n"
        "fi\n"
        "exit 0\n"
    )


def _tls_secret(crt: str = "Y2VydA==", key: str = "a2V5") -> dict:
    return {"type": "kubernetes.io/tls", "data": {"tls.crt": crt, "tls.key": key}}


class TestEdgeTlsShape:
    """check_edge_tls — consistency, plus the human-readable report."""

    def test_no_contract_is_a_noop(self, tmp_path):
        # An environment with no deployment config must be unaffected.
        rc, out, err = _run(tmp_path, "check_edge_tls", contract="")
        assert rc == 0, err
        assert out.strip() == ""

    def test_reports_a_non_tls_edge_and_its_port(self, tmp_path):
        rc, out, err = _run(tmp_path, "check_edge_tls", contract=_edge_contract())
        assert rc == 0, err
        assert "no TLS (plain HTTP)" in out
        assert "port 3000" in out
        # No hostname must read as an explanation, not as a blank.
        assert "load balancer address" in out

    def test_reports_load_balancer_termination(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_edge_tls",
            contract=_edge_contract(
                termination="nlb",
                port=443,
                hostname="fangorn.example.com",
                hostedZoneId="Z1",
                dnsMode="route53",
                certificateSource="acm-issued",
            ),
        )
        assert rc == 0, err
        assert "TLS terminates at the load balancer" in out
        assert "port 443" in out
        assert "fangorn.example.com" in out
        assert "acm-issued" in out

    def test_reports_envoy_termination_with_no_hostname(self, tmp_path):
        # Envoy termination with no hostname is a valid declared shape.
        rc, out, err = _run(
            tmp_path,
            "check_edge_tls",
            contract=_edge_contract(
                termination="envoy",
                port=443,
                certificateSource="in-cluster-secret",
                tlsSecretName=_SECRET,
            ),
        )
        assert rc == 0, err
        assert "TLS terminates at the Envoy proxy" in out
        assert "port 443" in out

    def test_rejects_envoy_with_no_secret_naming_the_field(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_edge_tls",
            contract=_edge_contract(termination="envoy", port=443),
        )
        assert rc != 0
        assert "edge.tlsSecretName" in err

    def test_rejects_envoy_alongside_an_acm_certificate(self, tmp_path):
        # Both ends terminating: the load balancer decrypts and forwards plain
        # HTTP into a listener expecting TLS.
        rc, out, err = _run(
            tmp_path,
            "check_edge_tls",
            contract=_edge_contract(
                termination="envoy",
                port=443,
                tlsSecretName=_SECRET,
                certificateArn="arn:aws:acm:us-west-2:1:certificate/x",
            ),
        )
        assert rc != 0
        assert "edge.certificateArn" in err

    def test_rejects_nlb_with_nothing_to_terminate_with(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_edge_tls",
            contract=_edge_contract(termination="nlb", port=443),
        )
        assert rc != 0
        assert "edge.certificateArn" in err
        assert "edge.hostedZoneId" in err

    def test_rejects_nlb_with_an_in_cluster_secret(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_edge_tls",
            contract=_edge_contract(
                termination="nlb", port=443, hostedZoneId="Z1", tlsSecretName=_SECRET
            ),
        )
        assert rc != 0
        assert "edge.tlsSecretName" in err

    def test_rejects_a_certificate_with_no_termination_point(self, tmp_path):
        rc, out, err = _run(
            tmp_path,
            "check_edge_tls",
            contract=_edge_contract(
                termination="none",
                certificateArn="arn:aws:acm:us-west-2:1:certificate/x",
            ),
        )
        assert rc != 0
        assert "edge.tls is none" in err

    def test_rejects_an_unrecognised_termination_point(self, tmp_path):
        rc, out, err = _run(
            tmp_path, "check_edge_tls", contract=_edge_contract(termination="alb")
        )
        assert rc != 0
        assert "expected none, nlb, or envoy" in err

    def test_rejects_a_malformed_contract(self, tmp_path):
        rc, out, err = _run(
            tmp_path, "check_edge_tls", contract=_contract(FANGORN_EDGE="{not json")
        )
        assert rc != 0
        assert "not valid JSON" in err


class TestEdgeTlsSecret:
    """check_edge_tls_secret — the failure that is worst to diagnose live.

    Nothing provisions this secret. Missing or malformed, the Gateway never
    reaches Programmed and every request is refused, with the reason buried in the
    Envoy Gateway controller's log.
    """

    _ENVOY: dict[str, object] = dict(
        termination="envoy",
        port=443,
        certificateSource="in-cluster-secret",
        tlsSecretName=_SECRET,
    )

    def _run_secret(self, tmp_path, kubectl_script: str, **edge: object):
        # check_edge_tls populates PREFLIGHT_EDGE, so run the pair as preflight
        # does rather than reaching into the function's state.
        return _run(
            tmp_path,
            "check_edge_tls >/dev/null; check_edge_tls_secret",
            contract=_edge_contract(**edge),
            kubectl_script=kubectl_script,
        )

    def test_noop_when_the_load_balancer_terminates(self, tmp_path):
        # There is no in-cluster secret in that shape; kubectl must not be called.
        rc, out, err = self._run_secret(
            tmp_path,
            'echo "kubectl SHOULD NOT BE CALLED" >&2; exit 1\n',
            termination="nlb",
            port=443,
            hostedZoneId="Z1",
            hostname="h",
            dnsMode="route53",
            certificateSource="acm-issued",
        )
        assert rc == 0, err
        assert "SHOULD NOT BE CALLED" not in err

    def test_passes_for_a_well_formed_secret(self, tmp_path):
        rc, out, err = self._run_secret(
            tmp_path, _kubectl_secret(secret=_tls_secret()), **self._ENVOY
        )
        assert rc == 0, err
        assert _SECRET in out
        assert "kubernetes.io/tls" in out

    def test_fails_when_the_secret_is_absent(self, tmp_path):
        rc, out, err = self._run_secret(
            tmp_path, _kubectl_secret(secret=None), **self._ENVOY
        )
        assert rc != 0
        assert "not found in namespace fangorn-gateway" in err
        # The remediation must be the exact command, not a description of it.
        assert "kubectl create secret tls" in err

    def test_warns_but_does_not_block_before_the_namespace_exists(self, tmp_path):
        # On a first deploy the gateway namespace does not exist yet, and failing
        # here would block the very deploy that creates it.
        rc, out, err = self._run_secret(
            tmp_path,
            _kubectl_secret(namespace_exists=False, secret=None),
            **self._ENVOY,
        )
        assert rc == 0, err
        assert "not checked" in err
        assert "kubectl create secret tls" in err

    @pytest.mark.parametrize(
        ("missing", "present"), [("tls.key", "tls.crt"), ("tls.crt", "tls.key")]
    )
    def test_fails_when_a_half_of_the_keypair_is_missing(
        self, tmp_path, missing, present
    ):
        secret = {"type": "kubernetes.io/tls", "data": {present: "eA=="}}
        rc, out, err = self._run_secret(
            tmp_path, _kubectl_secret(secret=secret), **self._ENVOY
        )
        assert rc != 0, f"{missing} missing was accepted"
        assert missing in err

    def test_fails_when_a_half_is_present_but_empty(self, tmp_path):
        secret = {
            "type": "kubernetes.io/tls",
            "data": {"tls.crt": "eA==", "tls.key": ""},
        }
        rc, out, err = self._run_secret(
            tmp_path, _kubectl_secret(secret=secret), **self._ENVOY
        )
        assert rc != 0
        assert "tls.key" in err

    def test_fails_on_the_wrong_secret_type(self, tmp_path):
        # The Gateway API only accepts kubernetes.io/tls; an Opaque secret with the
        # right keys still leaves the Gateway unprogrammed.
        secret = {"type": "Opaque", "data": {"tls.crt": "eA==", "tls.key": "eQ=="}}
        rc, out, err = self._run_secret(
            tmp_path, _kubectl_secret(secret=secret), **self._ENVOY
        )
        assert rc != 0
        assert "kubernetes.io/tls" in err
        assert "kubectl delete secret" in err

    def test_honours_a_non_default_gateway_namespace(self, tmp_path):
        kubectl = (
            'if [[ "$*" == *"-n edge-ns"* ]]; then\n'
            f"  cat <<'EOF'\n{json.dumps(_tls_secret())}\nEOF\n"
            "  exit 0\n"
            "fi\n"
            "exit 1\n"
        )
        rc, out, err = _run(
            tmp_path,
            "FANGORN_GATEWAY_NAMESPACE=edge-ns; "
            "check_edge_tls >/dev/null; check_edge_tls_secret",
            contract=_edge_contract(**self._ENVOY),
            kubectl_script=kubectl,
        )
        assert rc == 0, err
        assert "edge-ns" in out


_INFRA = Path(__file__).resolve().parents[2]
_REPO_ROOT = _INFRA.parents[1]


def _run_render_check(
    tmp_path: Path,
    *,
    spec: str = "review",
    interpreter: str | None = None,
    path: str = "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    repo_root: Path | None = None,
) -> tuple[int, str, str]:
    """Source _preflight.sh and call check_helm_render with a chosen interpreter.

    `interpreter` becomes PREFLIGHT_PYTHON. Passing a stub is how the WIRING is
    tested without a render: the invariants have their own suite, but "does
    preflight still run them, and does a failure still block" is a property of
    this shell function alone.
    """
    exports = [
        f"export INFRA_DIR={_q(str(_INFRA))}",
        f"export REPO_ROOT={_q(str(repo_root or _REPO_ROOT))}",
        "export TARGET=livetest",
        f"export CLUSTER_SPEC={_q(spec)}",
    ]
    if interpreter is not None:
        exports.append(f"export PREFLIGHT_PYTHON={_q(interpreter)}")
    driver = (
        "set -uo pipefail\n"
        + "\n".join(exports)
        + f'\nsource "{_PREFLIGHT}"\ncheck_helm_render\n'
    )
    result = subprocess.run(  # nosec B607
        ["bash", "-c", driver],
        capture_output=True,
        text=True,
        env={"PATH": path, "HOME": str(Path.home())},
        cwd=str(tmp_path),
    )
    return result.returncode, result.stdout, result.stderr


def _stub_python(tmp_path: Path, name: str, body: str) -> str:
    """A fake interpreter. `import yaml` must succeed for it to be selected."""
    path = tmp_path / name
    path.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == "-c" ]]; then exit 0; fi\n'  # the `import yaml` probe
        f"{body}\n"
    )
    path.chmod(0o755)
    return str(path)


class TestHelmRenderBridge:
    def test_a_failing_render_blocks_the_deploy(self, tmp_path):
        # The whole point of the bridge: a violated chart invariant must stop a
        # deploy, not warn. Advisory here would let the exact failures it detects
        # (routes to nothing, a Secret nobody creates) ship again.
        interpreter = _stub_python(
            tmp_path, "python-fail", 'echo "  ✗ broken" >&2\nexit 1'
        )
        rc, out, err = _run_render_check(tmp_path, interpreter=interpreter)
        assert rc != 0
        assert "broken" in err

    def test_a_passing_render_is_silent_about_failure(self, tmp_path):
        interpreter = _stub_python(tmp_path, "python-ok", 'echo "  ✓ fine"\nexit 0')
        rc, out, err = _run_render_check(tmp_path, interpreter=interpreter)
        assert rc == 0, err
        assert "fine" in out

    def test_the_module_is_called_with_the_resolved_spec(self, tmp_path):
        # review1..reviewN share the `review` spec, so the render must be of the
        # SPEC's charts. Passing TARGET here would look for values-review3.yaml
        # and fail every review deploy.
        interpreter = _stub_python(
            tmp_path, "python-argv", 'printf "%s\\n" "$@"\nexit 0'
        )
        rc, out, err = _run_render_check(
            tmp_path, spec="review", interpreter=interpreter
        )
        assert rc == 0, err
        assert "--env" in out
        assert "review" in out
        assert "render_invariants.py" in out
        assert "livetest" not in out

    def test_an_unscaffolded_environment_is_skipped_not_failed(self, tmp_path):
        # A cold bootstrap runs preflight BEFORE phase 1 creates the overlay.
        # Failing here would make `make bootstrap-env` impossible for a new env.
        rc, out, err = _run_render_check(tmp_path, spec="nosuchspec")
        assert rc == 0, err
        assert "not scaffolded yet" in out

    def test_no_usable_python_skips_with_the_fix(self, tmp_path):
        # Degrade to advisory rather than blocking a deploy on a tooling gap — but
        # say so, and say how to fix it, so the skip is not silent. Every candidate
        # in the fallback chain is made to fail: PATH holds only bash plus stub
        # interpreters, and REPO_ROOT points at a directory with no .venv.
        bindir = tmp_path / "nopython"
        bindir.mkdir()
        bash = shutil.which("bash")
        assert bash, "no bash on PATH"
        (bindir / "bash").symlink_to(bash)
        for name in ("python3", "python"):
            stub = bindir / name
            stub.write_text(f"#!{bash}\nexit 1\n")
            stub.chmod(0o755)
        rc, out, err = _run_render_check(
            tmp_path,
            interpreter=str(bindir / "python3"),
            path=str(bindir),
            repo_root=tmp_path / "no-repo",
        )
        assert rc == 0, err
        assert "skipped" in err
        assert "uv sync" in err
        assert "PREFLIGHT_PYTHON" in err

    @pytest.mark.parametrize("spec", ["review", "integ"])
    def test_the_real_module_passes_for_a_real_environment(self, tmp_path, spec):
        # One end-to-end pass through the actual renderer per real environment, so
        # the wiring is proved against the real module and not only stubs — and
        # over both composition shapes: review's static values file and integ's
        # .tpl, whose envsubst branch review never exercises.
        interpreter = str(_REPO_ROOT / ".venv" / "bin" / "python")
        if not Path(interpreter).exists():
            pytest.skip("no repo venv — run `uv sync --all-packages --all-groups`")
        rc, out, err = _run_render_check(tmp_path, spec=spec, interpreter=interpreter)
        assert rc == 0, err
        assert "every HTTPRoute has a Service behind it" in out
        assert "the Envoy service is a LoadBalancer" in out
