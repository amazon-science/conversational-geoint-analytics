"""A failed verify leg leaves the logs of the services it reached as an artifact.

The review env and its in-cluster traces are torn down once the MR merges, so a
hung execution (a chat turn whose event stream never ended) or a stalled
connector call could only be diagnosed from the review AWS account. `collect-pod-logs.sh` writes each pod's
logs to files the `.review-verify` after_script publishes on failure.

The script runs for real against a stub `kubectl`; the CI wiring is checked
statically, since the after_script only runs in a failed job against a live
cluster.
"""

from __future__ import annotations

import subprocess  # nosec B404
from fnmatch import fnmatch
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = _ROOT / "packages/infrastructure/scripts/collect-pod-logs.sh"

# What the `.review-verify` after_script collects: entmoot, the gateway, and
# every roots server (a quoted glob: labels are server ids, and every Roots
# server id, connector instances included, starts roots-).
_COLLECTED = (
    "entmoot",
    "entmoot-worker",
    "xylem",
    "'roots-*'",
)

# Stub kubectl: `get pods` prints $PODS ("<component> <pod>" lines, as the
# script's jsonpath does); `logs` echoes its args, and `--previous` succeeds
# only for pods named in $RESTARTED.
_KUBECTL = r"""#!/usr/bin/env bash
echo "$*" >> "$CALLS"
if [[ "$1" == get ]]; then
    [[ -n "${FAIL_GET:-}" ]] && exit 1
    printf '%b' "${PODS:-}"
    exit 0
fi
if [[ "$1" == logs ]]; then
    pod="$2"
    if [[ " $* " == *" --previous "* ]]; then
        [[ " ${RESTARTED:-} " == *" $pod "* ]] || exit 1
        echo "previous run of $pod: $*"
        exit 0
    fi
    echo "logs of $pod: $*"
fi
"""


def _run(
    tmp_path: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(_KUBECTL)
    kubectl.chmod(0o755)
    return subprocess.run(  # nosec B603
        ["bash", str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "CALLS": str(tmp_path / "calls"),
            **(env or {}),
        },
        timeout=30,
    )


class TestCollectPodLogs:
    def test_writes_one_log_per_pod_per_component(self, tmp_path: Path):
        out = tmp_path / "out"
        result = _run(
            tmp_path,
            "fangorn-platform",
            str(out),
            "entmoot",
            "entmoot-worker",
            env={
                "PODS": "entmoot api-a\\nentmoot api-b\\nentmoot-worker w-1\\n"
                "xylem x-1\\n"
            },
        )
        assert result.returncode == 0, result.stderr
        assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*.log")) == [
            "entmoot-worker/w-1.log",
            "entmoot/api-a.log",
            "entmoot/api-b.log",
        ]
        log = (out / "entmoot/api-a.log").read_text()
        assert "-n fangorn-platform" in log
        assert "--all-containers" in log
        assert "--timestamps" in log

    def test_log_since_bounds_the_window(self, tmp_path: Path):
        out = tmp_path / "out"
        _run(
            tmp_path,
            "ns",
            str(out),
            "entmoot",
            env={"PODS": "entmoot api-a\\n", "LOG_SINCE": "2026-11-03T20:42:00Z"},
        )
        assert (
            "--since-time=2026-11-03T20:42:00Z"
            in (out / "entmoot/api-a.log").read_text()
        )

    def test_no_log_since_reads_everything(self, tmp_path: Path):
        out = tmp_path / "out"
        _run(tmp_path, "ns", str(out), "entmoot", env={"PODS": "entmoot api-a\\n"})
        assert "--since-time" not in (out / "entmoot/api-a.log").read_text()

    def test_keeps_previous_log_only_for_restarted_pods(self, tmp_path: Path):
        out = tmp_path / "out"
        _run(
            tmp_path,
            "ns",
            str(out),
            "entmoot",
            env={
                "PODS": "entmoot api-a\\nentmoot api-b\\n",
                "RESTARTED": "api-b",
                "LOG_SINCE": "2026-11-03T20:42:00Z",
            },
        )
        assert not (out / "entmoot/api-a.previous.log").exists()
        previous = (out / "entmoot/api-b.previous.log").read_text()
        assert previous.startswith("previous run of api-b")
        # The crashed run predates the job, so the window must not cut it.
        assert "--since-time" not in previous

    def test_globs_match_component_labels(self, tmp_path: Path):
        """Connector Deployments are labelled by server name, so match by glob."""
        out = tmp_path / "out"
        result = _run(
            tmp_path,
            "ns",
            str(out),
            "xylem",
            "roots-geospatial-esri-*",
            "roots-geospatial-stac",
            env={
                "PODS": "roots-geospatial-esri-1 e1-a\\nroots-geospatial-esri-2 e2-a\\n"
                "roots-geospatial-stac s-a\\nroots-mlops-kserve k-a\\nxylem x-a\\n"
                "ui u-a\\n unlabelled-pod\\n"
            },
        )
        assert result.returncode == 0, result.stderr
        assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*.log")) == [
            "roots-geospatial-esri-1/e1-a.log",
            "roots-geospatial-esri-2/e2-a.log",
            "roots-geospatial-stac/s-a.log",
            "xylem/x-a.log",
        ]

    def test_log_tail_caps_every_container(self, tmp_path: Path):
        out = tmp_path / "out"
        _run(
            tmp_path,
            "ns",
            str(out),
            "xylem",
            env={"PODS": "xylem x-a\\n", "LOG_TAIL": "500", "RESTARTED": "x-a"},
        )
        assert "--tail=500" in (out / "xylem/x-a.log").read_text()
        assert "--tail=500" in (out / "xylem/x-a.previous.log").read_text()

    def test_no_log_tail_reads_every_line(self, tmp_path: Path):
        out = tmp_path / "out"
        _run(tmp_path, "ns", str(out), "xylem", env={"PODS": "xylem x-a\\n"})
        assert "--tail" not in (out / "xylem/x-a.log").read_text()

    def test_a_kubectl_failure_does_not_fail_the_job(self, tmp_path: Path):
        """It runs on the failure path; the test failure must stay the reason."""
        result = _run(
            tmp_path, "ns", str(tmp_path / "out"), "entmoot", env={"FAIL_GET": "1"}
        )
        assert result.returncode == 0
        assert "could not list pods in ns" in result.stderr

    def test_no_pods_is_reported_not_fatal(self, tmp_path: Path):
        result = _run(tmp_path, "ns", str(tmp_path / "out"), "entmoot")
        assert result.returncode == 0
        assert "no entmoot pods in ns" in result.stderr

    def test_missing_arguments_do_not_fail_the_job(self, tmp_path: Path):
        result = _run(tmp_path, "ns")
        assert result.returncode == 0
        assert "usage:" in result.stderr


class TestVerifyJobWiring:
    def test_collected_components_are_labels_the_chart_sets(self):
        templates = _ROOT / "packages/infrastructure/helm/fangorn/templates"
        for component, template in (
            ("entmoot", "entmoot.yaml"),
            ("entmoot-worker", "entmoot-worker.yaml"),
            ("xylem", "xylem.yaml"),
        ):
            text = (templates / template).read_text()
            assert f"app.kubernetes.io/component: {component}" in text
        # Connector Deployments take their server name as the component label.
        helpers = (templates / "_helpers.tpl").read_text()
        assert "app.kubernetes.io/component: {{ $name }}" in helpers

    def test_connector_globs_cover_every_review_connector(self):
        """Each roots server the review env deploys matches a collected glob."""
        values = yaml.safe_load(
            (_ROOT / "packages/infrastructure/clusters/review/values.yaml").read_text()
        )
        servers = [
            server["name"]
            for kind in values["roots"].values()
            if isinstance(kind, dict)
            for server in kind.get("servers") or []
        ]
        assert servers
        globs = [c.strip("'") for c in _COLLECTED if "*" in c]
        for name in servers:
            assert any(fnmatch(name, g) for g in globs), (
                f"connector {name} matches none of {globs}"
            )
