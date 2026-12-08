"""A stub ``kubectl`` that impersonates a cluster for the local-k3s guard.

``require-local-k3s.sh`` decides from three kubectl reads: the server's
``kubectl version -o json``, every node's ``spec.providerID``, and the current
context's API server URL. Every MODE=local script now runs that guard first,
so any suite that drives one of them offline needs a kubectl that answers those
reads. The defaults impersonate a single-node local k3s; the ``FAKE_KUBE_*``
environment variables turn it into EKS, a remote server or an unreachable one:

- ``FAKE_KUBE_GIT_VERSION``: serverVersion.gitVersion (default a ``+k3s`` build)
- ``FAKE_KUBE_PROVIDER_IDS``: newline-separated providerIDs, one per node; set
  it to the empty string for a cluster with no nodes (default one ``k3s://``)
- ``FAKE_KUBE_SERVER``: the API server URL (default loopback)
- ``FAKE_KUBE_CONTAINER_RUNTIME``: the first node's
  status.nodeInfo.containerRuntimeVersion (default k3s's containerd), which
  helm-deploy-observability.sh reads locally to pick Fluent Bit's log format
  and import-k3s-image.sh reads to choose how to load built images
- ``FAKE_KUBE_UNREACHABLE=true``: ``version`` and ``get`` fail like a dead server
- ``FAKE_KUBE_LOG``: when set, every invocation's argv is appended to this file

Any other invocation exits 0 with no output, unless the caller supplies its own
``fallthrough`` body, which runs with the original arguments.
"""

from __future__ import annotations

from pathlib import Path

K3S_GIT_VERSION = "v1.35.5+k3s1"
EKS_GIT_VERSION = "v1.33.5-eks-3025e55"

_STUB = r"""#!/usr/bin/env bash
if [[ -n "${FAKE_KUBE_LOG:-}" ]]; then
    printf '%s\n' "$*" >> "$FAKE_KUBE_LOG"
fi
_unreachable="${FAKE_KUBE_UNREACHABLE:-false}"
case "$1" in
    version)
        printf '{"clientVersion":{"gitVersion":"v1.35.0"}'
        if [[ "$_unreachable" == "true" ]]; then
            printf '}\n'
            echo "The connection to the server was refused" >&2
            exit 1
        fi
        printf ',"serverVersion":{"major":"1","gitVersion":"%s","platform":"linux/amd64"}}\n' \
            "${FAKE_KUBE_GIT_VERSION-__K3S__}"
        exit 0
        ;;
    config)
        if [[ "$2" == "current-context" ]]; then
            echo "whatever-the-machine-calls-it"
            exit 0
        fi
        if [[ "$2" == "view" && "$*" == *cluster.server* ]]; then
            printf '%s' "${FAKE_KUBE_SERVER-https://127.0.0.1:6443}"
            exit 0
        fi
        ;;
    get)
        if [[ "$2" == "nodes" && "$*" == *providerID* ]]; then
            if [[ "$_unreachable" == "true" ]]; then
                echo "The connection to the server was refused" >&2
                exit 1
            fi
            ids="${FAKE_KUBE_PROVIDER_IDS-k3s://node-a}"
            [[ -n "$ids" ]] && printf '%s\n' "$ids"
            exit 0
        fi
        if [[ "$2" == "nodes" && "$*" == *containerRuntimeVersion* ]]; then
            if [[ "$_unreachable" == "true" ]]; then
                echo "The connection to the server was refused" >&2
                exit 1
            fi
            printf '%s' "${FAKE_KUBE_CONTAINER_RUNTIME-containerd://2.1.4-k3s1}"
            exit 0
        fi
        ;;
esac
__FALLTHROUGH__
"""


def fake_kubectl_script(fallthrough: str = "exit 0") -> str:
    """Return the stub's source, ending in ``fallthrough`` for other calls."""
    return _STUB.replace("__K3S__", K3S_GIT_VERSION).replace(
        "__FALLTHROUGH__", fallthrough
    )


def install_fake_kubectl(bindir: Path, fallthrough: str = "exit 0") -> Path:
    """Write the stub as ``bindir/kubectl`` (executable) and return its path."""
    path = bindir / "kubectl"
    path.write_text(fake_kubectl_script(fallthrough))
    path.chmod(0o755)
    return path
