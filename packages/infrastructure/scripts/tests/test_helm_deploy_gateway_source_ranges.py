"""Values-file resolution and the edge network ACL in helm-deploy-gateway.sh.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

Two things this pins, both of which surface as a silent unreachability:

1. **No fallback to another environment's values file.** Falling back to
   `values-review.yaml` for an environment with no file of its own hands that
   environment review's MCP server list (routes to Services nothing creates) and
   review's fixed NLB source-range allowlist, and every health check still
   passes. So resolution is keyed on CLUSTER_SPEC — the review slots
   review1..reviewN share the `review` spec's file by declaration, the same
   mapping `_deploy-common.sh` already applies — and an unresolvable spec is a
   named error, not an inheritance.

2. **Source ranges come from the edge contract and are printed.** The edge ACL is
   a field of `FANGORN_EDGE` (`edge.sourceRanges` in the deployment config); the
   script turns it into one `--set` that owns the whole list, and says what it did
   either way. A change to who can reach the load balancer must never be
   something an operator has to go looking for.

helm/kubectl/aws are stubbed on PATH, so the test is offline and asserts the flag
decision rather than a real deploy.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl

_SCRIPT = Path(__file__).resolve().parents[1] / "helm-deploy-gateway.sh"
_INFRA = Path(__file__).resolve().parents[2]

_REVIEW_RANGES = ["3.13.153.44/32", "3.139.152.90/32", "18.219.150.194/32"]


def _edge(source_ranges: list[str]) -> str:
    """A no-TLS edge document carrying just the source-range ACL under test."""
    return json.dumps({
        "termination": "none",
        "port": 3000,
        "scheme": "internet-facing",
        "sourceRanges": source_ranges,
    })


def _run(
    tmp_path: Path,
    *,
    cluster_spec: str = "review",
    target: str = "livetest",
    source_ranges: list[str] | None = [],
    installed_ranges: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run helm-deploy-gateway.sh (MODE=aws) with helm/kubectl/aws stubbed.

    The helm stub records its argv and exits 0; aws exits non-zero so no SSM
    parameter resolves (the edge comes from FANGORN_EDGE below). `source_ranges`
    is the ACL the resolved edge carries: the default empty list is the "no
    restriction" case, and `source_ranges=None` publishes no edge document at all
    (the script then defaults to a no-TLS, no-restriction edge).
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    get_values = json.dumps(
        {"envoyService": {"loadBalancerSourceRanges": installed_ranges}}
        if installed_ranges
        else {}
    )
    (bindir / "helm").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == "get" && "$2" == "values" ]]; then\n'
        f"  printf '%s\\n' '{get_values}'\n"
        "  exit 0\n"
        "fi\n"
        f'printf "%s\\n" "$@" > "{tmp_path}/helm-args.txt"\n'
        "exit 0\n"
    )
    # Impersonates a local k3s, so the MODE=local run passes the k3s guard.
    install_fake_kubectl(bindir)
    (bindir / "aws").write_text("#!/usr/bin/env bash\nexit 1\n")
    for name in ("helm", "aws"):
        (bindir / name).chmod(0o755)

    env = {
        "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(Path.home()),
        "TARGET": target,
        "CLUSTER_SPEC": cluster_spec,
        "MODE": "aws",
        "FANGORN_SKIP_CONFIG": "true",
        "AWS_ACCOUNT": "123456789012",
        "AWS_DEFAULT_REGION": "us-west-2",
    }
    if source_ranges is not None:
        env["FANGORN_EDGE"] = _edge(source_ranges)
    env.update(extra_env or {})
    return subprocess.run(  # nosec B607
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(_INFRA),
    )


def _helm_args(tmp_path: Path) -> str:
    path = tmp_path / "helm-args.txt"
    return path.read_text() if path.exists() else ""


class TestNoInheritanceFromAnotherEnvironment:
    def test_unknown_spec_fails_instead_of_falling_back(self, tmp_path):
        result = _run(tmp_path, cluster_spec="nosuchspec")
        assert result.returncode != 0, result.stdout
        assert not (tmp_path / "helm-args.txt").exists(), (
            "helm ran for an environment with no values file of its own — "
            "something is still falling back"
        )
        assert "values-review.yaml" not in result.stderr

    def test_the_failure_names_the_fix(self, tmp_path):
        result = _run(tmp_path, cluster_spec="nosuchspec")
        combined = result.stderr + result.stdout
        assert "no gateway values file for spec 'nosuchspec'" in combined
        assert "values-nosuchspec.yaml" in combined
        assert "values-nosuchspec.yaml.tpl" in combined
        assert "no fallback to another environment's file" in combined
        assert "values-template.yaml" in combined

    def test_review_slots_share_the_review_spec(self, tmp_path):
        """review1..reviewN legitimately share one config.

        The line is between sharing a spec BY DECLARATION (CLUSTER_SPEC, which
        _deploy-common.sh maps review* to) and inheriting a file by fallback. The
        first is intended, the second is the defect, so a target named review3
        must resolve values-review.yaml.
        """
        result = _run(tmp_path, target="review3", cluster_spec="review")
        assert result.returncode == 0, result.stderr
        assert "values-review.yaml" in _helm_args(tmp_path)

    def test_explicit_values_file_still_wins(self, tmp_path):
        override = tmp_path / "my-values.yaml"
        override.write_text("envoyProxy:\n  replicas: 1\n")
        result = _run(
            tmp_path,
            cluster_spec="nosuchspec",
            extra_env={"VALUES_FILE": str(override)},
        )
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert str(override) in args
        assert "values-review.yaml" not in args


class TestSourceRangesReachHelm:
    def test_configured_ranges_become_one_set_flag(self, tmp_path):
        result = _run(tmp_path, source_ranges=_REVIEW_RANGES)
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        joined = ",".join(_REVIEW_RANGES)
        assert f"envoyService.loadBalancerSourceRanges={{{joined}}}" in args, args

    def test_one_flag_owns_the_whole_list(self, tmp_path):
        """A list literal, not indexed assignments.

        Per-index `--set foo[0]=` leaves any other index a values file declared in
        place, so an operator narrowing the ACL would silently keep the wider
        entries. The `{a,b}` form replaces the list outright.
        """
        result = _run(tmp_path, source_ranges=["10.0.0.0/8", "192.0.2.10/32"])
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "loadBalancerSourceRanges[0]" not in args
        assert "loadBalancerSourceRanges={10.0.0.0/8,192.0.2.10/32}" in args

    def test_empty_ranges_pass_no_flag(self, tmp_path):
        """An empty list is "no restriction" — no flag, and not refused."""
        result = _run(tmp_path, source_ranges=[])
        assert result.returncode == 0, result.stderr
        assert "loadBalancerSourceRanges" not in _helm_args(tmp_path)

    def test_no_edge_contract_is_no_restriction(self, tmp_path):
        """No edge document at all resolves to a no-TLS, no-restriction edge.

        The edge ACL rides the edge contract, so its absence is "no restriction",
        the same as an empty list — there is no separate unresolved-ACL state to
        refuse.
        """
        result = _run(tmp_path, source_ranges=None)
        assert result.returncode == 0, result.stderr
        assert "loadBalancerSourceRanges" not in _helm_args(tmp_path)

    def test_dropping_a_live_acl_with_no_contract_is_refused(self, tmp_path):
        """Losing an ACL fails OPEN, so it is guarded like the 443 listener.

        With no contract the edge resolves to no source ranges; if the installed
        gateway still restricts the load balancer, proceeding would drop that ACL
        and open it to every source. The deploy must refuse rather than widen it.
        """
        result = _run(tmp_path, source_ranges=None, installed_ranges=["3.13.153.44/32"])
        assert result.returncode != 0, result.stdout
        assert not (tmp_path / "helm-args.txt").exists(), "helm upgrade ran anyway"
        assert "Proceeding would drop that ACL" in result.stderr
        assert "restricts the load balancer to 3.13.153.44/32" in result.stderr

    def test_dropping_a_live_acl_with_an_empty_contract_is_refused(self, tmp_path):
        """A resolved contract carrying no sourceRanges is the reachable case.

        Someone drops the allowlist from config/deployments/review.yaml: the edge
        resolves fine but with empty sourceRanges, and without this guard the next
        deploy opens the fleet. This is the branch the no-contract guard misses.
        """
        result = _run(tmp_path, source_ranges=[], installed_ranges=["3.13.153.44/32"])
        assert result.returncode != 0, result.stdout
        assert not (tmp_path / "helm-args.txt").exists(), "helm upgrade ran anyway"
        assert "Proceeding would drop that ACL" in result.stderr

    def test_declaring_open_over_a_live_acl_is_allowed(self, tmp_path):
        """0.0.0.0/0 is the escape hatch: an explicit widen, not an omission."""
        result = _run(
            tmp_path, source_ranges=["0.0.0.0/0"], installed_ranges=["3.13.153.44/32"]
        )
        assert result.returncode == 0, result.stderr
        assert "loadBalancerSourceRanges={0.0.0.0/0}" in _helm_args(tmp_path)

    def test_the_effective_value_is_printed_when_set(self, tmp_path):
        result = _run(tmp_path, source_ranges=_REVIEW_RANGES)
        assert f"Edge ACL restricted to: {','.join(_REVIEW_RANGES)}" in result.stdout

    def test_the_absence_is_printed_too(self, tmp_path):
        """Silence would read as "restricted" to an operator watching the log."""
        result = _run(tmp_path, source_ranges=[])
        assert "Edge ACL: no restriction" in result.stdout

    def test_widening_to_everything_is_called_out(self, tmp_path):
        """An explicit 0.0.0.0/0 widens exposure, so it must say so."""
        result = _run(tmp_path, source_ranges=["0.0.0.0/0"])
        assert result.returncode == 0, result.stderr
        assert "0.0.0.0/0" in result.stdout
        assert "open to every source" in result.stdout

    def test_a_narrow_list_is_not_reported_as_open(self, tmp_path):
        result = _run(tmp_path, source_ranges=["10.0.0.0/8", "0.0.0.0/8"])
        assert result.returncode == 0, result.stderr
        assert "open to every source" not in result.stdout


class TestLocalModeIsUnaffected:
    def test_local_deploy_passes_no_source_ranges(self, tmp_path):
        """k3s has no NLB, so the local path passes no source ranges at all."""
        result = _run(tmp_path, target="local", extra_env={"MODE": "local"})
        assert result.returncode == 0, result.stderr
        args = _helm_args(tmp_path)
        assert "loadBalancerSourceRanges" not in args
        assert "values-local.yaml" in args
