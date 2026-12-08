"""The entmoot-worker pod runs hardened, as the script scheduler and UI do.

Agent-written cells run in this pod, so it gets the same pod and container
security context the scheduler has: a numeric non-root user, RuntimeDefault
seccomp, no privilege escalation and no capabilities. Local hot reload mounts
the host's source tree and keeps the unhardened shape, as the scheduler does.
"""

from helm_test_helpers import find_manifest, render_aws_env, render_local_env


def _worker_pod(manifests: list[dict]) -> dict:
    deployment = find_manifest(manifests, "Deployment", "entmoot-worker")
    assert deployment is not None, "entmoot-worker Deployment not rendered"
    return deployment["spec"]["template"]["spec"]


def _worker_container(pod: dict) -> dict:
    return next(c for c in pod["containers"] if c["name"] == "entmoot-worker")


class TestTheWorkerPodIsHardened:
    def test_the_pod_runs_as_a_numeric_non_root_user_under_runtime_default(self):
        context = _worker_pod(render_aws_env("review"))["securityContext"]

        assert context["runAsNonRoot"] is True
        assert isinstance(context["runAsUser"], int)
        assert context["seccompProfile"] == {"type": "RuntimeDefault"}

    def test_the_container_cannot_escalate_and_holds_no_capabilities(self):
        container = _worker_container(_worker_pod(render_aws_env("review")))

        assert container["securityContext"] == {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
        }

    def test_local_hot_reload_keeps_the_scheduler_s_local_shape(self):
        pod = _worker_pod(render_local_env())

        assert "securityContext" not in pod
        assert "securityContext" not in _worker_container(pod)
