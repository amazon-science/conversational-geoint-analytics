# VPC-CNI network-policy pod-sandbox race on fresh Karpenter nodes

**Date:** 2026-08-04 (investigated) · 2026-08-13 (closed)
**Status:** Closed — documented decision. Root cause identified as an
agent-readiness race under EKS Auto Mode with no in-repo code lever; mitigation
is churn reduction (ticket item 2, warm floor), with residual GPU-path risk accepted and
noted (see §8).
**Ticket:** `upstream#696` (severity 3 — transient/self-healing)
**Affected:** Any pod carrying/covered by a NetworkPolicy that lands as the first
workload on a freshly-provisioned EKS Auto Mode (Karpenter) node — observed on
review8 (xylem, warden, roots-analytics, roots-kserve, roots-mlops) and review2.
**Trigger:** Cold node + NetworkPolicy present → the managed VPC-CNI
network-policy agent isn't Ready when the first pods land, so sandbox creation
fails until the kubelet retries.

## TL;DR

On a freshly-provisioned Karpenter node, pod sandbox creation intermittently
fails with:

```
failed to create pod sandbox ... plugin type="aws-cni" ... failed to setup network policy
```

The pod sits in `ContainerCreating` until the kubelet's sandbox retry succeeds.
Every observed instance **self-healed** (pods reached `Running` with `0
restarts`), so this is severity-3: transient, self-recovering, but it delays
core-service startup and was the upstream feeder of the script-scheduler
lost-tick issue (mitigated in `upstream!418`, merged).

The race fires **only** where both conditions hold: (1) at least one
NetworkPolicy selects the pod (or the CNI must program namespace policy state
before the sandbox is ready), and (2) the node is cold — the managed
policy-enforcement agent hasn't reached Ready. The cluster runs **EKS Auto
Mode**, which fully manages the VPC CNI and its network-policy agent, so the
usual node-side levers (agent version pinning, `ENABLE_NETWORK_POLICY`
readiness gating, startup taints removed on CNI-ready) are **not exposed to us
in-repo**. That constraint — not the race mechanism itself — is what shapes the
fix options and the final decision.

## 1. What exists today

### 1.1 Cluster topology — EKS Auto Mode

- `packages/infrastructure/aws/lib/stacks/eks-stack.ts:92-123` —
  `eks.CfnCluster` with `computeConfig.enabled: true`,
  `nodePools: ["general-purpose","system"]`. Auto Mode manages Karpenter, the
  VPC CNI, and the network-policy agent as a platform component.
- `packages/infrastructure/aws/lib/config/constants.ts:47` — EKS version
  `"1.34"`. The **platform version** (which is what governs the managed-CNI
  build) is not pinned in-repo and can only be read from the live cluster.
- No `CfnAddon` for `vpc-cni` anywhere in the CDK, and no
  `ENABLE_NETWORK_POLICY` / `NETWORK_POLICY_ENFORCING_MODE` / `aws-node` config
  in Helm or scripts. Enforcement is whatever the Auto Mode default is.

### 1.2 The NetworkPolicy surface that triggers the race

Fangorn defines fail-closed NetworkPolicies (tight egress allowlists). Each is a
pod that, when scheduled first onto a cold node, needs the policy agent Ready
before its sandbox can be programmed. Five are defined in the `fangorn` chart:

- `helm/fangorn/templates/mlops-networkpolicy.yaml:15` — KServe ISVC serving
  pods (egress restricted to DNS/S3/IMDS).
- `helm/fangorn/templates/script-scheduler.yaml:137`
- `helm/fangorn/templates/entmoot-worker.yaml:165`
- `helm/fangorn/templates/valkey.yaml:84`
- `helm/fangorn/templates/mlflow.yaml:205`

Local dev differs: `helm/fangorn-dev/templates/valkey.yaml:92` notes k3s uses
its own default NetworkPolicy enforcer, so this race is an **AWS-only**
phenomenon — it cannot reproduce on the local k3s cluster. (This is also why the
§7 live diagnostics could not be run from a dev desktop; see §7/§8.)

### 1.3 The one existing mitigation

`helm/fangorn/templates/script-scheduler.yaml:18-28` — the script-scheduler
CronJob carries `backoffLimit: 1` and `activeDeadlineSeconds: 110`, with a
comment explicitly naming "a cold-node VPC-CNI sandbox race" as the reason for
the in-tick retry. This is a per-tick retry bandaid on one workload, not a
root-cause fix, and it is the only in-repo acknowledgement of the race.

### 1.4 Warm-floor NodePool (partial churn mitigation, already present)

`packages/infrastructure/clusters/review/infrastructure.yaml:135` defines a
`platform-base` NodePool, and `:208` a low-priority balloon Deployment
(`replicas: 1`, `priorityClassName: warm-floor-balloon`, `pause:3.10`) that
holds ~one node warm so platform pods don't cold-start. **Caveat:** the NodePool
requirements allow-list only `m`/`c` commodity categories
(`infrastructure.yaml:160`) and specific families
(`m5a`/`m6a`/`m6i`/`m7i`/`c6a`/`c6i`/`c7i`, `infrastructure.yaml:172`) — it warms
general-purpose/compute nodes but **not GPU nodes**. The chart's own NodePool
(`helm/fangorn/templates/karpenter-nodepools.yaml`) defines no GPU family
either. The mlops training/serving path (the workload most exposed to cold-node
scheduling) gets no warm-floor coverage today.

### 1.5 No node-side startup gating in-repo

`helm/fangorn/templates/karpenter-nodepools.yaml` renders no `startupTaints` and
no `taints` (verified: zero occurrences) — consistent with Auto Mode owning node
bootstrap. There is no in-repo taint we could gate on "policy agent Ready" and
have Karpenter remove.

## 2. Why the race happens

Kubernetes pod startup on a new node is roughly: node registers → kubelet
admits pods → CRI creates the pod sandbox → the CNI plugin (`aws-cni`) wires the
sandbox's network, **including programming any applicable network policy** →
containers start. On a cold node the managed network-policy agent (a DaemonSet
pod that itself must schedule, pull, and become Ready) can lose the footrace
against the first application pod. When the CNI tries to `setup network policy`
against an agent that isn't serving yet, sandbox creation fails and the kubelet
retries with backoff until the agent is Ready — hence `Running, 0 restarts`
after a short delay.

This is a **sandbox-creation** failure, not a running-pod traffic failure. Two
consequences that correct tempting misconceptions:

- It does **not** consume a Job's `backoffLimit` — the failing unit is the
  sandbox, retried on the *same* pod by the kubelet, not the pod/Job itself.
  A `backoffLimit: 0` Job does not die from this race directly.
- The standard-vs-strict network-policy *enforcement mode* is about how
  post-start traffic is treated before rules converge; it is **not** the crux
  here. The crux is agent **readiness at sandbox-creation time**.

## 3. Blast radius

Ranked by how the delay actually bites each workload (all self-heal on sandbox
retry; the differences are in what the *startup delay* costs):

| Workload | NetworkPolicy | Retry posture | Residual risk from the delay |
|---|---|---|---|
| script-scheduler CronJob | `script-scheduler.yaml:137` | `backoffLimit: 1`, `activeDeadlineSeconds: 110` | Lost tick if the sandbox delay + run exceeds 110s. Already mitigated (`upstream!418`). |
| mlops training Job | *(no netpol on the Job; ISVC serving has one)* | `job_manifest.py:215` `backoffLimit: 0`, `job_manifest.py:213` `activeDeadlineSeconds: timeout` | **A long sandbox delay eats the training timeout budget** → `DeadlineExceeded` with no retry. Most consequential model-training-path risk; not instant death but a real failure mode on cold GPU nodes the warm floor doesn't cover (§1.4). |
| KServe ISVC serving pods | `mlops-networkpolicy.yaml:15` | KServe/knative reconcile retries | Slower first-inference readiness; self-heals. |
| xylem / warden / roots-* | none directly, but namespace policy state | Deployment reschedules | Startup delay only; observed and recovered on review8. |
| entmoot-worker, valkey, mlflow | respective netpols | controller/Deployment retries | Startup delay only. |

The through-line: everything self-heals, so the question is not "does it break"
but "what does the cold-start delay cost the workload." Only two paths convert
the delay into a real failure — script-scheduler (already mitigated) and the
training Job's deadline budget.

## 4. What we can and can't control under Auto Mode

**Cannot (managed by Auto Mode):** the CNI/network-policy agent image version,
its readiness gating, whether pods are admitted before the agent is Ready,
node bootstrap ordering, startup taints on Auto Mode nodes. These are the
levers a self-managed vpc-cni addon would expose (`ENABLE_NETWORK_POLICY`,
agent DaemonSet tuning, a bootstrap taint removed on CNI-ready) — none are
addressable from this repo.

**Can control:** (a) how much cold-node scheduling happens at all (NodePool
warm floor / consolidation tuning — §1.4); (b) per-workload resilience to a
slow start (retry/deadline budgets, e.g. the training Job); (c) which EKS
**platform version** the cluster runs (indirectly — by choosing to bump), if a
newer managed-CNI build fixes the timing.

## 5. Fix directions evaluated

**(a) Agent readiness / platform-managed gating.** The race mechanism (§2) is
an agent-DaemonSet-slow-to-Ready timing problem. Under Auto Mode the agent
version, its readiness gating, and pod-admission ordering are all AWS-managed
and not exposed in-repo (§4). There is **no code lever** here; the only in-repo
action is to file the finding and track whether a platform-version bump
(option c) resolves it. **Not actionable in-repo.**

**(b) Churn reduction / warm floor.** The most actionable in-repo lever. The
`platform-base` warm floor already removes most cold-node scheduling for
`m`/`c` platform nodes; extending an analogous warm floor (or a small
always-on capacity reservation) to the GPU/mlops family would shrink the window
where the training path lands on a cold node. Ties directly to the ticket's item 2.
**Selected as the mitigation** (see §8).

**(c) EKS platform-version bump.** Out of our direct control and gated on a live
version read we could not obtain (§7). Left as a tracked follow-up, not a fix
for this ticket.

**(b′) Per-workload resilience (adjacent, cheap).** Independent of a/b/c:
giving the mlops training Job the same treatment script-scheduler got — a small
retry budget and/or a deadline that accounts for cold-start — would neutralize
the one path where the delay becomes a hard failure (§3). This does not fix the
race; it stops the race from costing a training run. **Recommended as a
separately-shippable hardening**, not folded into this close-out.

## 6. Why this closes as a documented decision (not a code change)

The ticket's acceptance criteria are:

1. **Root cause identified** (agent version / readiness gating / platform
   version).
2. **Either a concrete fix, or a documented decision that churn-reduction (item 2)
   is the mitigation with residual risk noted.**

Criterion 1 is satisfied by the architectural analysis: the failure is an
**agent-readiness race** — the managed network-policy agent DaemonSet is not
Ready when the first policy-selected pods land on a cold Auto Mode node (§2).
All three candidate sub-causes (agent *version*, agent *readiness gating*,
*platform version*) resolve to the same owner: they are properties of the EKS
Auto Mode managed CNI, none of which are exposed in-repo (§4). Live §7
confirmation was **not obtainable** at close time (§7) — but that does not leave
the root cause ambiguous, because every candidate leads to the same in-repo
conclusion: no code lever on the agent itself.

Given that, criterion 2 resolves to the **documented-decision** branch the
ticket explicitly permits: churn reduction (item 2) is the mitigation, with residual
risk noted (§8).

## 7. Live diagnostics — attempted, not obtainable at close

The §7 confirmation commands (below) require a review cluster **currently
exhibiting the race**. At close time:

- Review clusters are **ephemeral** — `clusters/review/infrastructure.yaml`
  documents that the `fangorn` release is `helm uninstall`-ed between pipelines;
  the warm-floor balloon survives precisely because it is not part of the
  release. No review cluster was provisioned/reachable (`aws eks list-clusters`
  returned empty under the available profile).
- The only live cluster available was the local **k3s** dev environment, which
  uses its own NetworkPolicy enforcer (§1.2) and **cannot reproduce** this
  AWS-Auto-Mode-only race.

The commands are retained so the next engineer who catches a review cluster
mid-race can attach empirical confirmation to the (already-identified) root
cause:

```bash
# 1. Which managed CNI / network-policy agent is running, and its readiness?
kubectl -n kube-system get ds -o wide | grep -Ei 'aws-node|cni|network-policy'
kubectl -n kube-system get pods -o wide -l k8s-app=aws-node
kubectl -n kube-system get ds aws-node -o jsonpath='{.spec.template.spec.containers[*].image}{"\n"}'

# 2. Node age vs. the failing pod's sandbox events — is the pod landing before
#    the agent DaemonSet pod is Ready on that node?
kubectl get nodes --sort-by=.metadata.creationTimestamp -o wide
kubectl -n <ns> describe pod <stuck-pod> | grep -A5 -i 'sandbox\|network policy\|FailedCreatePodSandBox'
kubectl -n kube-system get pods -o wide --field-selector spec.nodeName=<cold-node>

# 3. EKS platform version (governs the managed-CNI build):
aws eks describe-cluster --name <cluster> --query 'cluster.{version:version,platformVersion:platformVersion}'
```

## 8. Resolution

**Root cause (acceptance criterion 1):** an **agent-readiness race** under EKS
Auto Mode. On a cold Karpenter node, the managed VPC-CNI network-policy agent
DaemonSet is not Ready when the first NetworkPolicy-selected pod's sandbox is
created, so `aws-cni` fails to `setup network policy` and the kubelet retries
until the agent is Ready. The three candidate sub-causes (agent version,
readiness gating, platform version) are all Auto-Mode-managed and expose no
in-repo lever (§4). Live confirmation was not obtainable at close (§7); the
identification rests on the architectural analysis, which is unambiguous as to
in-repo consequence.

**Decision (acceptance criterion 2):** close on the ticket's explicitly-allowed
**documented-decision** path — **churn reduction (item 2) is the accepted
mitigation**:

- The existing `platform-base` warm floor (§1.4) already removes most cold-node
  scheduling for `m`/`c` platform nodes, which is why xylem/warden/roots-* now
  recover quickly and the script-scheduler tick is protected (`backoffLimit: 1`,
  `upstream!418`).
- No dedicated code change is landed for the race itself, because the only
  effective lever (the managed agent's readiness) is not in our control.

**Residual risk (noted, accepted):**

1. **GPU / mlops training path is uncovered.** The warm floor does not warm GPU
   families (§1.4), so a training Job can still land on a cold GPU node; combined
   with `job_manifest.py:215` `backoffLimit: 0` and a deadline set to the
   training timeout (`:213`), a long sandbox delay can burn into the timeout
   budget and surface as `DeadlineExceeded` with no retry (§3). This is the one
   path where the transient race can become a hard failure. Accepted for now
   rather than paying standing GPU cost for a warm floor.

**Tracked follow-ups (out of scope for this close):**

- **Item 2 (warm floor / churn):** if GPU cold-starts prove to cost real training
  runs, extend an analogous warm floor (or a small always-on reservation) to the
  GPU family. This is the concrete home for any future fix.
- **(b′) training-Job resilience:** in its own scoped change, give the mlops
  training Job a small retry budget and/or a cold-start-aware deadline so the
  race cannot cost a training run. Independent of the race root cause.
- **(c) platform-version bump:** when the cluster's EKS platform version is next
  read, check AWS release notes for a network-policy-agent readiness/timing fix
  and note whether it removes the race.
