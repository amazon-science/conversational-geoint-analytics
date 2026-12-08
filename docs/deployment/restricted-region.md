# Deploying to a restricted region

Some regions do not offer the managed services Fangorn defaults to (Aurora
Serverless v2, ElastiCache Serverless), or constrain what you may create (no
VPC creation, no public egress, no ACM public issuance). Every one of those
assumptions is a configuration choice. This page works through a deployment
that overrides all of them, in one config file.

Nothing here requires editing CDK or Helm source.

If the region also has **no public internet**, pair this with
[Deploying with pre-bundled containers](air-gapped.md) — that covers getting the
images and charts in without egress; this page covers the service substitutions.
The two are independent choices and most restricted regions need both.

## The constraints, and the config for each

| Constraint | Config |
|---|---|
| Not us-east-1 | omit `region` (discovered) or set it |
| Deploy into an existing VPC | `network.mode: import` + `vpcId` + subnet ids |
| No VPC endpoint creation | `network.createVpcEndpoints: false` |
| No Aurora Serverless v2 | `database.mode: aurora-provisioned` + `instanceClass` |
| No ElastiCache Serverless | `cache.mode: node-based` + `nodeType`/`nodeCount` |
| No RDS Proxy | `database.proxyEnabled: false` |
| Bring your own TLS certificate | `edge.tls: nlb` + `edge.certificateArn` |
| The load balancer must not hold the private key | `edge.tls: envoy` + `edge.tlsSecretName` |
| No DNS name of your own at all | omit `edge.hostname` — 443 still serves |
| DNS managed outside Route 53 | `edge.dns: external` (derived when no zone is set) |
| No public subnet for the load balancer | `edge.scheme: internal` |
| Firewall-registerable addresses, no Elastic IPs | `edge.scheme: internal` + `edge.privateIps` |
| Restrict who can reach the load balancer | `edge.sourceRanges: [<CIDR>, …]` (empty = no restriction) |
| No public-internet egress | `connectors.externalDataEnabled: false` |
| Region uses a private CA (not in public trust) | `trust.caBundleSecretName` |
| No Amazon Cognito | `identity.provider: keycloak` + `identity.keycloak.url` |

## A worked config

```yaml
environment: my-region
# account/region discovered from your AWS credentials, or pin them:
# account: "123456789012"
# region: eu-central-1

# Deploy into a VPC you already have — nothing network-level is created.
network:
  mode: import
  vpcId: vpc-0abc123def456
  cidr: 10.20.0.0/16          # your existing VPC's actual CIDR
  privateSubnetIds: [subnet-0aa, subnet-0bb, subnet-0cc]
  publicSubnetIds: [subnet-0dd, subnet-0ee, subnet-0ff]
  createVpcEndpoints: false

# Provisioned Aurora instead of Serverless v2, and no RDS Proxy.
# TLS is enforced at the engine (rds.force_ssl) so the direct connection is
# still encrypted.
database:
  mode: aurora-provisioned
  proxyEnabled: false
  instanceClass: db.r6g.xlarge

# Node-based ElastiCache instead of Serverless.
cache:
  mode: node-based
  nodeType: cache.r6g.large
  nodeCount: 2

# Your own domain + your own certificate, terminated at the load balancer; DNS
# managed outside AWS (derived, since no hosted zone is set).
edge:
  tls: nlb
  hostname: fangorn.example.internal
  certificateArn: arn:aws:acm:eu-central-1:123456789012:certificate/your-imported-cert

# No public connectors — the platform runs on its internal services only.
connectors:
  externalDataEnabled: false

# The region's TLS is signed by a private CA not in the public trust store.
# Name the secret the certs manifest materializes (see below); it is mounted into
# every pod so all outbound TLS (AWS APIs, DB, service-to-service) verifies.
trust:
  caBundleSecretName: region-ca
```

Declare that CA secret in the region's certs manifest so every deploy
re-materializes it (immutable, deterministic — it heals a clobbered secret
instead of causing one) rather than a hand-made `kubectl create secret`, which is
un-owned and prone to resetting to a broken state. Drop the CA PEM under the
git-ignored `certs/` dir and name it in `config/deployments/<spec>-certs.yaml`:

```yaml
# config/deployments/<spec>-certs.yaml   (the CA PEM itself lives in certs/, git-ignored)
caBundle:
  secretName: region-ca
  file: region-root-ca.pem
```

`helm-deploy-fangorn.sh` runs `materialize-certs.sh` from this manifest before
helm mounts the secret. See [bring-your-own-connector.md](bring-your-own-connector.md).

## What each choice does

- **`network.mode: import`** — `NetworkStack` consumes your VPC via
  `fromVpcAttributes`; every downstream stack uses the subnets you supply. You
  are responsible for those subnets having outbound routing and carrying the
  load-balancer discovery tags (`kubernetes.io/role/elb` on public,
  `kubernetes.io/role/internal-elb` on private).
- **`createVpcEndpoints: false`** — none of the interface/gateway endpoints are
  created; the platform assumes your VPC already routes privately to in-region
  AWS services.
- **`database.mode: aurora-provisioned` + `proxyEnabled: false`** — fixed-size
  Aurora instances, no proxy. TLS moves from the proxy to the engine
  (`rds.force_ssl=1`) and the DSN uses `sslmode=require`, so the direct
  connection is never plaintext.
- **`cache.mode: node-based`** — an ElastiCache replication group (multi-AZ +
  failover above one node), encrypted in transit and at rest. Speaks the same
  Valkey protocol, so the platform is unchanged.
- **`edge.tls: nlb` + `edge.certificateArn`** — the load balancer terminates TLS
  with your certificate on 443; no ACM public issuance. With no hosted zone,
  `edge.dns` derives to `external`, so nothing writes DNS records — after the
  deploy, point a record at the load balancer address it prints. If the load
  balancer must not hold the private key at all, use `edge.tls: envoy` with
  `edge.tlsSecretName` instead; and if you have no hostname at all, omit
  `edge.hostname` — 443 is served either way. See [Edge TLS](edge-tls.md) for the
  full set of shapes and the certificate rotation runbook.
- **`connectors.externalDataEnabled: false`** — every connector that reaches a
  public host is dropped (both its pod and its gateway route). See
  [Bring your own connector](bring-your-own-connector.md) to add an internal
  data source. This also signals a no-egress deploy, whose basemap draws no
  tiles until the UI points at a reachable tile source — see the tile-source
  note in [air-gapped deployment](air-gapped.md#notes-and-gotchas).
- **`trust.caBundleSecretName`** — mounts your region's private CA into every
  platform pod (including the db-init migration job) and points
  `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` / `AWS_CA_BUNDLE` / `NODE_EXTRA_CA_CERTS`
  at it. Without this, a region whose CA is not in the public trust store fails
  *every* outbound TLS call — AWS API, database, service-to-service — so this is
  usually the first thing such a region needs. The CA key inside the secret must
  be named `ca.pem`.
- **`identity.provider: keycloak`** — no Cognito user pool is created at all;
  the auth stack instead publishes the connection details for a Keycloak instance
  you run, and the platform (UI + Warden) validates its tokens. `keycloak.url` is
  required; `realm`/`clientId` default to `fangorn`/`fangorn-ui`. The client
  secret is **not** in the config file — the stack creates
  `fangorn-<env>-keycloak-client-secret` in Secrets Manager for you to fill in
  after the first deploy. This is the choice for any region where Cognito does
  not exist.

## Check it resolves, then deploy

```bash
TARGET=my-region make new-env         # scaffold, then paste the config above
cd packages/infrastructure/aws
npx tsx lib/outputs/values-generator.ts --env my-region --cdk-context
```

The `--cdk-context` output is exactly the `-c` flags the deploy passes to CDK —
you should see `databaseMode=aurora-provisioned`, `dbProxyEnabled=false`,
`cacheMode=node-based`, `networkMode=import`, and so on. If a value is missing
there, it would not have taken effect.

```bash
TARGET=my-region make bootstrap-env-check     # preflight: also confirms your
                                              # imported VPC/subnets + cert ARN
                                              # actually exist, and the Bedrock
                                              # model is reachable — before any
                                              # resource is created
TARGET=my-region make bootstrap-env-dry-run   # + a real cdk diff, still no changes
TARGET=my-region make bootstrap-env           # deploy
```

Preflight matters most here: a constrained-region config leans on
operator-supplied resources (an imported VPC, an imported certificate), and
those are exactly the ids a typo or wrong region breaks. Preflight describes each
one against your account and names the fix before the deploy touches anything.
See [What preflight and dry-run catch](verification-and-teardown.md#what-preflight-and-dry-run-catch).

## Still gated

These are declared in the schema but not yet implemented; a config that selects
one is refused at resolve time, naming it:

- In-cluster PostgreSQL / Valkey pods (`database.mode: in-cluster`,
  `cache.mode: in-cluster`) — for a region with no managed database or cache at
  all. Use provisioned/node-based managed services until these land.
