# The edge: TLS, ports, and certificate rotation

"Edge" is everything a caller meets before it reaches a Fangorn service: the load
balancer, which network it faces and which addresses it answers on, the Envoy
proxy, the hostname, and the TLS certificate. Different networks need different
shapes there — one terminates TLS on the load balancer with a certificate from
ACM, another cannot let a load balancer hold a private key at all, a third has no
DNS of its own and no public subnet to put a load balancer in.

You declare that shape once, in the `edge:` block of
`packages/infrastructure/config/deployments/<env>.yaml`. Everything else — which
port the gateway listens on, whether an ACM certificate is created, whether
external-dns writes records, what the Envoy listener looks like — is derived from
it. Nothing else is hand-edited.

## The one decision

`edge.tls` says where TLS terminates. Everything else in the block is what that
choice needs.

| `edge.tls` | Port | Who holds the private key | Needs |
|---|---|---|---|
| `none` | 3000 | nobody — plain HTTP | nothing |
| `nlb` | 443 | the load balancer (ACM) | `hostedZoneId` **or** `certificateArn` |
| `envoy` | 443 | only the cluster | `tlsSecretName` |

Two rules worth stating plainly, because both were once false:

- **Every TLS-terminating shape is on 443, with or without a hostname.**
  `edge.hostname` is optional throughout. An environment that brings its own
  certificate and manages DNS elsewhere is a first-class shape.
- **`edge.tls: none` is not a degenerate case.** It is what local k3s and the
  ephemeral review environments run: reached on the load balancer's own address
  over plain HTTP, on the gateway port.

## Configuring each shape

### No TLS — local and review

Omit the block entirely.

```yaml
environment: review
profile: managed-aws
```

The gateway serves HTTP on 3000. Nothing is issued, no records are written, and
there is no certificate to manage. This is the fastest route to a working
cluster.

### Load balancer terminates, certificate issued for you

```yaml
edge:
  tls: nlb
  hostname: fangorn.example.com
  hostedZoneId: Z0123456789ABCDEFGHIJ
```

An ACM certificate is requested and DNS-validated in that zone, attached to the
load balancer, and external-dns writes the record. The load balancer decrypts and
forwards plain HTTP to the gateway's 443 listener.

### Load balancer terminates, certificate you already have

For a region where public ACM issuance is unavailable, or where your certificate
comes from a private CA. Import it into ACM first, then name the ARN.

```yaml
edge:
  tls: nlb
  hostname: fangorn.example.internal
  certificateArn: arn:aws:acm:eu-central-1:123456789012:certificate/your-cert
  # Optional: pin the load balancer's TLS policy. Omit for the AWS default.
  tlsPolicy: ELBSecurityPolicy-TLS13-1-2-2021-06
```

No zone, so `edge.dns` derives to `external`: nothing writes DNS records. After
the deploy, point a record at the load balancer address it prints.

`hostname` may be omitted here too — the edge still serves 443. Set it if you
have a name, because it is also what the UI's auth callback and CORS origins are
built from.

### Envoy terminates — no key material on the load balancer

```yaml
edge:
  tls: envoy
  hostname: fangorn.example.com
  tlsSecretName: fangorn-edge-tls
```

The load balancer becomes a TCP passthrough and holds no certificate at all — no
ACM certificate is created, and the private key never enters AWS. The Envoy proxy
terminates TLS on 443 and presents a Kubernetes secret you create. Choose this
when a load balancer must not hold key material, or when ACM is not available.

### Envoy terminates, no hostname at all

The bring-your-own-DNS / air-gapped posture. Nothing here needs DNS or ACM.

```yaml
edge:
  tls: envoy
  tlsSecretName: fangorn-edge-tls
```

The gateway serves 443 with the secret's certificate. Requests are matched on
path only, so any name that resolves to the load balancer works.

## Where the load balancer sits, and on which addresses

`edge.scheme` says which network the load balancer faces. It is independent of
`edge.tls` — a private network can serve plain HTTP, and an internet-facing edge
can terminate at Envoy.

| `edge.scheme` | Subnets | Stable addresses |
|---|---|---|
| `internet-facing` (default) | `network.publicSubnetIds` | one Elastic IP per subnet, allocated by the deploy |
| `internal` | `network.privateSubnetIds` | the addresses you declare in `edge.privateIps`, or ones the load balancer chooses |

```yaml
edge:
  tls: envoy
  tlsSecretName: fangorn-edge-tls
  scheme: internal
  privateIps: [10.0.10.20, 10.0.11.20, 10.0.12.20]
```

One address per private subnet, each inside that subnet's CIDR, in the same order.
Omit `privateIps` and the load balancer picks its own — which works, but they
change on rebuild and cannot be pre-registered with a firewall.

The addresses are **declared, not allocated**: the load balancer claims exactly
these when it is created, so you can hand the list to another team once and then
modify or replace the load balancer without reissuing anything. That holds only
while they stay claimable — nothing reserves them, so put the edge in subnets
dedicated to the load balancer, not shared with pod or node interfaces. In a busy
subnet something else can take one while the load balancer is absent, and the
recreate then fails with the other team's allowlist already stale.

`TARGET=<env> make bootstrap-env-check` proves all of it against the account
before a deploy: that the edge subnets are the right kind for the scheme (a public
subnet is one whose route table has an internet-gateway route), that each declared
address falls inside one of them, and that nothing else currently holds one. These
address and subnet checks run for an **imported** VPC (`network.mode: import`),
whose subnets already exist. A **created** VPC's subnets do not exist until the
deploy builds them, so there only the count-per-zone rule is checked at synth —
`bootstrap-env-check` announces that `edge.privateIps` was not verified.

## Who can reach the edge

`edge.sourceRanges` is the load balancer's IP allowlist — the CIDR blocks allowed
to reach it, rendered to the Service's `loadBalancerSourceRanges`. It is a field of
the declared edge, independent of `edge.tls` and `edge.scheme`.

```yaml
edge:
  sourceRanges:              # RFC 5737 documentation ranges — replace with yours
    - 192.0.2.10/32
    - 198.51.100.20/32
```

Empty (the default) is **no restriction** — the chart omits the field and the load
balancer answers any source the surrounding network already admits. A non-empty
list is applied as one Helm list literal, so it replaces the default outright
rather than being unioned with anything. Removing `edge.sourceRanges` from a live
environment **fails the deploy** (see *What the deploy refuses* below) rather than
silently widening the load balancer; widening a live allowlist requires an
explicit `0.0.0.0/0`.

Two rules this exists to hold:

- **The ACL lives in config, not in a Helm values file.** A values file is copied
  and inherited between environments; an edge network ACL must never be, or one
  environment silently ends up behind another's allowlist while every health check
  still reports green. A render test forbids any gateway values file from declaring
  `loadBalancerSourceRanges`.
- **No partition infers a default.** An isolated-partition deployment whose own
  network boundary is the only gate declares nothing here (or `0.0.0.0/0`), exactly
  like any other environment — the partition name does not decide who may reach the
  load balancer. Malformed CIDRs are refused at the config boundary, because a
  malformed entry admits no traffic while the load balancer still reports healthy.

## What the deploy refuses

Losing edge protection fails *open* — a dropped 443 listener or a dropped ACL
looks healthy from every angle — so the gateway deploy refuses rather than weaken
what is already installed. Each refusal names the fix.

| The deploy refuses when… | Because | To proceed |
|---|---|---|
| the resolved edge terminates no TLS, but the installed gateway does | a `helm upgrade`/rollback would drop the 443 listener while pods stay healthy | set `edge.tls` to match, or export `FANGORN_EDGE` |
| the resolved edge declares no `sourceRanges`, but the installed gateway restricts the load balancer | the ACL would vanish and the load balancer would answer every source | set `edge.sourceRanges`, or declare `0.0.0.0/0` to widen it **deliberately** |
| `edge.tls: envoy` but no secret exists (checked by preflight) | the 443 listener would have no certificate to present | create the `kubernetes.io/tls` secret first |
| a `sourceRanges` entry is not an IPv4 CIDR | a malformed entry black-holes the load balancer while it reports healthy | fix the CIDR in the deployment config |

The installed edge is read from the live release (`helm get values -a`), so these
guards survive even when the SSM parameters an older check relied on are gone. A
first deploy onto a cluster with no release yet has nothing to protect and is not
refused.

## NPE certificate storage

When Envoy terminates, the certificate and key live in **one Kubernetes Secret of
type `kubernetes.io/tls`, in the `fangorn-gateway` namespace**, named by
`edge.tlsSecretName`. The Gateway API's `certificateRefs` reads it directly.

The deployment config carries only the **name**. The key material is never in git,
never in an SSM parameter, and never in a Helm values file.

That storage choice is deliberate, and the two obvious alternatives were rejected:

- **Not cert-manager.** Gateway TLS would then depend on an operator that is
  itself reached *through* the gateway — a bootstrap circularity, in the exact
  situation (first deploy, or a broken edge) where you most need TLS to come up.
- **Not External Secrets.** An air-gapped target may have no secret store to sync
  from, and adding one as a hard dependency of the edge is the same circularity
  in a different shape.

So: an operator supplies the secret, and the platform's job is to **fail fast and
loudly** when it is missing or malformed rather than to manage it. Three layers do
that, deliberately overlapping because each catches the mistake at a different
time:

| Layer | Catches | When |
|---|---|---|
| Config resolve / CDK synth | `tls: envoy` with no `tlsSecretName` | before any resource exists |
| `make bootstrap-env-check` | the named secret missing, wrong type, or missing a half of the keypair | before the deploy runs |
| Helm chart `required` | a secret name that never reached the chart | at template render |

### Creating the secret

Do this **after** the cluster exists and **before** deploying the gateway.

```bash
kubectl create namespace fangorn-gateway   # if it does not exist yet
kubectl create secret tls fangorn-edge-tls \
  --cert=/path/to/tls.crt \
  --key=/path/to/tls.key \
  -n fangorn-gateway
```

`tls.crt` must be the full chain — leaf first, then any intermediates. A leaf-only
certificate will serve, but clients that do not already hold your intermediate
will fail to verify, which presents as an intermittent trust error rather than an
obvious misconfiguration.

Confirm it before deploying:

```bash
TARGET=<env> make bootstrap-env-check
```

Preflight reports the effective edge shape and validates the secret:

```
  ✓ edge: TLS terminates at the Envoy proxy on port 443; host fangorn.example.com; cert in-cluster-secret
  ✓ edge TLS secret 'fangorn-edge-tls' present in fangorn-gateway (kubernetes.io/tls, cert + key)
```

## Rotation runbook

Rotate before expiry, and whenever a key may have been exposed. The rotation is a
secret update plus a proxy restart; the Gateway, the config, and CDK are all
untouched.

Nothing rotates this automatically. Put the expiry date in whatever calendar your
team actually reads — a certificate that expires at the edge takes the whole
platform offline, and the failure mode is a TLS handshake error with no pod
unhealthy and no alarm from the platform itself.

### 1. Check what is currently served

```bash
kubectl get secret fangorn-edge-tls -n fangorn-gateway \
  -o jsonpath='{.data.tls\.crt}' | base64 -d | openssl x509 -noout -subject -dates
```

### 2. Verify the new material before installing it

A mismatched pair is the most common rotation error, and it is silent until Envoy
reloads. These two digests must be identical:

```bash
openssl x509 -noout -modulus -in new-tls.crt | openssl sha256
openssl rsa  -noout -modulus -in new-tls.key | openssl sha256
```

Check the chain and the names it covers:

```bash
openssl x509 -noout -text -in new-tls.crt | grep -A1 'Subject Alternative Name'
openssl verify -CAfile your-ca-chain.pem new-tls.crt
```

If `edge.hostname` is set, the certificate must cover that name.

### 3. Replace the secret in place

Keep the same secret name — `edge.tlsSecretName` and the Gateway's
`certificateRefs` both point at it, so renaming would mean a config change and a
redeploy.

```bash
kubectl create secret tls fangorn-edge-tls \
  --cert=new-tls.crt --key=new-tls.key \
  -n fangorn-gateway \
  --dry-run=client -o yaml | kubectl apply -f -
```

`--dry-run=client | kubectl apply` is an atomic replace. Do **not** `kubectl
delete` first: between the delete and the create, the Gateway has no certificate
to present.

### 4. Roll the proxy

Envoy Gateway watches the secret and should push the new certificate within
seconds. Force it if the old certificate is still being served:

```bash
kubectl rollout restart deployment \
  -n fangorn-gateway -l gateway.envoyproxy.io/owning-gateway-name=fangorn
kubectl rollout status deployment \
  -n fangorn-gateway -l gateway.envoyproxy.io/owning-gateway-name=fangorn
```

### 5. Confirm what is being served

```bash
kubectl get gateway fangorn -n fangorn-gateway \
  -o jsonpath='{.status.conditions[?(@.type=="Programmed")].status}{"\n"}'

openssl s_client -connect <load-balancer-address>:443 \
  -servername fangorn.example.com </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -dates
```

The dates must be the new certificate's. If they are not, the proxy has not
reloaded — repeat step 4.

### Rolling back

Keep the previous certificate and key until the new one is confirmed serving.
Rolling back is step 3 with the old files.

### Rotating an ACM certificate instead (`edge.tls: nlb`)

There is no in-cluster secret to rotate. An ACM-issued certificate
(`hostedZoneId` set) renews itself as long as the validation record stays in the
zone. An imported one does not: import the replacement, update
`edge.certificateArn`, and redeploy the ingress stack and the gateway.

## Diagnosing a broken edge

| Symptom | Likely cause |
|---|---|
| Connection refused on 443, works on 3000 | the edge resolved to `tls: none`. Check `edge.tls` and re-run preflight — it prints the effective shape. (On an environment that was already terminating TLS, the gateway deploy **refuses** this rather than dropping the 443 listener — see *What the deploy refuses*.) |
| Gateway never reaches `Programmed` | the TLS secret is missing, is not `kubernetes.io/tls`, or is missing `tls.crt`/`tls.key`. `make bootstrap-env-check` names which. |
| TLS handshake fails, pods all healthy | expired certificate, or a certificate that does not cover the requested name. |
| Every request fails through the load balancer, direct to the pod works | both ends are terminating. `edge.tls: envoy` requires the load balancer to pass TLS through: remove any `aws-load-balancer-ssl-*` annotations from the environment's gateway values file. The gateway deploy warns when it sees this. |
| Clients intermittently reject the certificate | `tls.crt` is leaf-only; include the intermediates. |

To see what a deployed environment's edge actually is, without the repo:

```bash
aws ssm get-parameter --name /fangorn/<env>/gateway/edge \
  --query Parameter.Value --output text | jq
```

## Where this is implemented

| Concern | File |
|---|---|
| The derivation and its validation | `packages/infrastructure/aws/lib/config/edge.ts` |
| Operator-facing schema | `packages/infrastructure/aws/lib/config/deployment-config.ts` |
| Which subnets the scheme resolves to | `packages/infrastructure/aws/lib/config/network-placement.ts` |
| Elastic IPs, ACM certificate, the published contract | `packages/infrastructure/aws/lib/stacks/ingress-stack.ts` |
| Gateway listeners | `packages/infrastructure/helm/gateway/templates/gateway.yaml` |
| Deploy-time wiring | `packages/infrastructure/scripts/helm-deploy-gateway.sh` |
| Preflight checks | `packages/infrastructure/scripts/_preflight.sh` (`check_edge_tls*`, `check_load_balancer_placement`) |

Outbound trust — making the platform's pods trust a private CA for calls they
*make* — is a separate concern from the edge. See `trust.caBundleSecretName` in
the [configuration reference](configuration-reference.md) and
[Deploying to a restricted region](restricted-region.md).
