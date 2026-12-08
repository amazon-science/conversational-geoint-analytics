# NetworkPolicy enforcement on EKS

The `fangorn` chart renders NetworkPolicies for the pods that need a boundary:
the chat worker, the script scheduler, MLflow, the InferenceServices, and the
self-hosted LLM path (LiteLLM and Ollama) where it is enabled. Local k3s
enforces them with its own CNI. EKS Auto Mode stores them and enforces none of
them until the VPC CNI's policy controller is switched on.

## Turning enforcement on

The controller reads one ConfigMap:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: amazon-vpc-cni
  namespace: kube-system
data:
  enable-network-policy-controller: "true"
```

An environment declares it in `clusters/<env>/network-policy.yaml`.
`helm-deploy-fangorn.sh` applies that file only after `helm upgrade` succeeds,
so the controller starts against the policies the deploy just rendered. A
failed upgrade leaves enforcement as it was. Turning it on before Helm would
enforce the previous release's policies, which may not allow what the new pods
need (for example the worker's path to RDS Proxy), until Helm rewrote them.
Every entry point that deploys the chart (CI, `deploy-aws.sh`,
`bootstrap-env.sh`, `install.sh`) goes through that script. `kubectl apply` is
idempotent, so each deploy reapplies the file.

Auto Mode runs no `aws-node` DaemonSet, so no add-on owns this ConfigMap and
nothing else creates it. It is not part of the Helm release, so it survives
`helm uninstall`.

Nodes keep the default NodeClass's `DefaultAllow`: a pod that no policy selects
stays unrestricted, and a pod a policy selects gets only what its policies
allow. Nothing in the chart assumes deny-by-default.

`review`, `integ` and `template` declare the ConfigMap, so any environment
scaffolded from `template` starts enforced. `render_invariants.ENFORCEMENT_PENDING`
lists the EKS overlays that render policies and don't enforce them yet; it is
empty now.

## What checks it

- `helm/render_invariants.py` fails an EKS overlay that renders NetworkPolicies
  without the ConfigMap, and any overlay that declares it in `infrastructure.yaml`
  or `platform.yaml`, which are applied before Helm. It runs in the helm-tests CI
  suite and in `_preflight.sh`, so it blocks both a merge and a bring-up.
  `local` is exempt from the first check (k3s enforces). An overlay listed in `ENFORCEMENT_PENDING` warns instead of
  failing, and a test fails if that list names an overlay that already
  enforces.
- `scripts/tests/test_helm_deploy_network_policy.py` runs
  `helm-deploy-fangorn.sh` with helm and kubectl stubbed and fails if the file is
  applied before the upgrade, after a failed upgrade, or by any other script.
- After every AWS deploy, once the file is applied, `helm-deploy-fangorn.sh` runs
  `verify-network-policy-enforcement.sh`. The VPC CNI's controller writes a
  PolicyEndpoint for each NetworkPolicy it enforces, so the check fails the
  deploy if a policy in `fangorn-platform` or `fangorn-mlops` has none within
  `FANGORN_POLICY_ENDPOINT_WAIT_SECONDS` (default 120). A cluster that does
  not switch the controller on is named in a warning.
- `helm/tests/test_network_policy_otel_egress.py` pairs every policy with the
  pods it selects and fails if one of them exports traces to a collector its
  policy does not allow. Every policy whose pods export traces allows the
  collector's namespace on the endpoint's port, and the chart refuses an
  `observability.otelEndpoint` that names no port.
- The same file fails if any policy uses `ipBlock.except`. The VPC CNI enforces
  an excepted range as a deny that overrides every other rule of the pod's
  policies, while upstream Kubernetes and k3s take the union of the rules. A
  policy with `except` would behave one way in development and another on EKS.

## What each policy allows

Each policy is defined next to the workload it guards:
`entmoot-worker.yaml`, `script-scheduler.yaml`, `litellm.yaml`, `ollama.yaml`,
`valkey.yaml`, `mlflow.yaml` and `mlops-networkpolicy.yaml` (every
InferenceService) under `helm/fangorn/templates/`. Anything a selected pod's
policies don't list is refused once enforcement is on.

The EKS-only destinations are all covered: Aurora behind RDS Proxy and
ElastiCache by port rules to any address, the Pod Identity agent at
`169.254.170.23`, the VPC interface endpoints on 443, and node-local CoreDNS at
the service CIDR's `.10` address by the port 53 rule to any address. The VPC
CNI requires a Service's port to equal its container port, and every Fangorn
Service maps to a container port of the same number.

Pod-selector peers resolve to pod IPs that the controller rewrites as pods come
and go, so a pod's first seconds can fall before its address reaches a peer's
list. A call made in that window can be refused; a caller that retries
recovers.

## Rolling it out

Turning enforcement on changes what every selected pod can reach, so each
environment is its own change:

1. Review: enforcement turns on at the next platform deploy of each slot,
   whichever merge request deploys there. That slot's verify and UI E2E suites
   must then pass with the controller on, and the deploy's PolicyEndpoint check
   proves it. `kubectl apply` never removes the ConfigMap, so a slot stays
   enforced for every later deploy, including one from a branch without this
   overlay, until the slot is rebuilt. A merge request that turns enforcement
   on keeps its slot until it merges, and its slot is rebuilt if it is
   abandoned. To back it out, set the key to `"false"` in the overlay, add the
   overlay to `ENFORCEMENT_PENDING`, and redeploy.
2. An existing overlay listed in `ENFORCEMENT_PENDING`: after review has run
   the full suite enforced, one change adds that overlay's `network-policy.yaml` and removes it from `ENFORCEMENT_PENDING` in the same
   commit.
3. Production and new environments: anything scaffolded from `template` starts
   enforced. An existing environment outside `clusters/` follows step 2 for its
   own overlay.
