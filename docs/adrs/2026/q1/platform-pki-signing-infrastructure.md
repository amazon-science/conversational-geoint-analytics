# Platform PKI and signing infrastructure

> **Status:** Draft
> **Component:** Platform-wide (Warden, Helm, CDK, all services)
> **Last updated:** March 2026

## Overview

Fangorn's execution tokens are ES256 JWTs signed by Warden. Today the signing key is either ephemeral (lost on restart) or manually injected via an environment variable. There is no trust hierarchy, no CA bundle distribution, and no mechanism for external systems to verify tokens. Internal service-to-service communication has no TLS.

This design introduces a corporate PKI-backed signing infrastructure where a certificate authority issues an X.509 certificate for Warden's signing key. The corporate CA root is distributed to all pods as a trusted CA bundle, enabling both internal token verification and external system integration.

### Current state

```mermaid
graph LR
    subgraph current ["Current signing flow"]
        warden["🛡️ Warden<br/><i>Ephemeral EC P-256 key</i>"]
        extauthz["ext_authz<br/><i>Local verify via<br/>in-process public key</i>"]
        services["Other services<br/><i>No direct verification</i>"]
        external["External systems<br/><i>Cannot verify</i>"]
    end
    warden -->|"signs"| extauthz
    warden -.->|"no path"| external
    services -->|"HTTP to Warden"| warden
    style warden fill:#BFDBFE,color:#000
    style extauthz fill:#BFDBFE,color:#000
    style external fill:#FED7AA,color:#000
```

| Problem | Impact |
|---------|--------|
| Ephemeral signing key | Tokens invalidated on pod restart; replicas can't verify each other's tokens |
| No trust hierarchy | Consumers must pre-share Warden's specific public key |
| No CA bundle distribution | Pods can't verify corporate-signed certs or tokens |
| No JWKS endpoint for execution tokens | External systems have no way to fetch the verification key |
| No internal TLS | Service-to-service traffic is plaintext within the cluster |

---

## Design

### Certificate hierarchy

```
Corporate Root CA
└── Intermediate CA (optional, managed by org)
    └── Fangorn Platform CA (ACM Private CA or cert-manager CA)
        ├── Warden Signing Certificate (EC P-256, for JWT signing)
        ├── Service TLS Certificates (for mTLS, future)
        └── ...
```

The corporate root CA is the trust anchor. Everything downstream is verifiable by trusting the root.

### Two distribution layers

| Layer | What | Where | How |
|-------|------|-------|-----|
| **Signing key** | Warden's EC P-256 private key + X.509 certificate chain | Warden pods only | Secrets Manager → ExternalSecret → K8s Secret → volume mount |
| **CA bundle** | Corporate root CA certificate (+ any intermediates) | All pods | ConfigMap → volume mount + environment variables |

### Target state

```mermaid
graph TB
    subgraph pki ["Corporate PKI"]
        rootca["🏢 Corporate Root CA"]
        intca["Intermediate CA"]
        rootca --> intca
    end
    subgraph aws ["AWS"]
        sm["Secrets Manager<br/><i>Warden signing key PEM +<br/>certificate chain</i>"]
        intca -->|"issues cert"| sm
    end
    subgraph eks ["EKS Cluster"]
        subgraph infra ["fangorn-infrastructure"]
            eso["ExternalSecrets<br/><i>Syncs signing key</i>"]
        end
        subgraph platform ["fangorn-platform"]
            cabundle["ConfigMap<br/><i>ca-bundle.crt</i>"]
            secret["Secret<br/><i>warden-signing-key</i>"]
            warden["🛡️ Warden<br/><i>Signs JWTs with x5c header</i>"]
            jwks["/.well-known/jwks.json<br/><i>Public key + cert chain</i>"]
            services["Other services<br/><i>Trust CA bundle</i>"]
        end
        subgraph external ["External"]
            ext["External systems<br/><i>Verify via JWKS or CA</i>"]
        end
    end
    sm --> eso
    eso --> secret
    secret --> warden
    warden --> jwks
    cabundle --> warden
    cabundle --> services
    jwks --> ext
    jwks --> services
    style warden fill:#BFDBFE,color:#000
    style rootca fill:#FED7AA,color:#000
    style cabundle fill:#BBF7D0,color:#000
    style secret fill:#BFDBFE,color:#000
```

---

## Signing key provisioning

### Certificate issuance

The signing key lifecycle follows a CSR (certificate signing request) flow so the private key is never handled by the CA:

1. **Generate** an EC P-256 private key
2. **Create CSR** with subject identifying the Warden service (e.g., `CN=warden.fangorn.internal, O=<Corp>`)
3. **Submit CSR** to corporate CA (or ACM Private CA) for signing
4. **Receive** the signed X.509 certificate + intermediate chain
5. **Store** the private key PEM and certificate chain in AWS Secrets Manager as a single secret with two properties:
   - `signing_key`: PEM-encoded EC P-256 private key
   - `certificate_chain`: PEM-encoded certificate chain (leaf + intermediates, no root)

### Secrets Manager structure

```
fangorn-{env}-warden-signing-key
├── signing_key: "-----BEGIN EC PRIVATE KEY-----\n..."
└── certificate_chain: "-----BEGIN CERTIFICATE-----\n..."
```

### ExternalSecret resource

Extends the existing ExternalSecrets pattern (same `ClusterSecretStore`, same IRSA role):

```yaml
apiVersion: external-secrets.io/v1beta1
kind: ExternalSecret
metadata:
  name: warden-signing-key
  namespace: fangorn-platform
spec:
  refreshInterval: 1h
  secretStoreRef:
    name: aws-secrets-manager
    kind: ClusterSecretStore
  target:
    name: warden-signing-key
  data:
    - secretKey: SIGNING_KEY_PEM
      remoteRef:
        key: fangorn-{env}-warden-signing-key
        property: signing_key
    - secretKey: CERTIFICATE_CHAIN
      remoteRef:
        key: fangorn-{env}-warden-signing-key
        property: certificate_chain
```

### Warden Helm template changes

Mount the signing key secret and set environment variables:

```yaml
env:
  - name: WARDEN_SIGNING_KEY_PEM
    valueFrom:
      secretKeyRef:
        name: warden-signing-key
        key: SIGNING_KEY_PEM
  - name: WARDEN_SIGNING_CERT_CHAIN
    valueFrom:
      secretKeyRef:
        name: warden-signing-key
        key: CERTIFICATE_CHAIN
  - name: WARDEN_REQUIRE_SIGNING_KEY
    value: "true"
```

---

## CA bundle distribution

### What goes in the bundle

The CA bundle contains the corporate root CA certificate (and any intermediates needed to complete the chain). This is **not** the signing key or leaf certificate — it's the trust anchor that lets any pod verify anything signed under the corporate CA.

### ConfigMap resource

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: corporate-ca-bundle
  namespace: fangorn-platform
data:
  ca-bundle.crt: |
    -----BEGIN CERTIFICATE-----
    <corporate root CA>
    -----END CERTIFICATE-----
    -----BEGIN CERTIFICATE-----
    <intermediate CA, if any>
    -----END CERTIFICATE-----
```

For environments where the CA cert itself is sensitive or rotated externally, this can be an ExternalSecret instead of a ConfigMap.

### Pod-level mount and environment variables

The corporate PKI bundle includes public CA signing, so it serves as a complete trust store — no concatenation with the system CA bundle needed. Mount it directly and point all CA environment variables at it.

Applied to all Fangorn service pods via the shared Helm template helper:

```yaml
# Volume definition
volumes:
  - name: ca-bundle
    configMap:
      name: corporate-ca-bundle

# Volume mount
volumeMounts:
  - name: ca-bundle
    mountPath: /etc/ssl/certs/corporate-ca-bundle.crt
    subPath: ca-bundle.crt
    readOnly: true

# Environment variables
env:
  - name: AWS_CA_BUNDLE
    value: /etc/ssl/certs/corporate-ca-bundle.crt
  - name: REQUESTS_CA_BUNDLE
    value: /etc/ssl/certs/corporate-ca-bundle.crt
  - name: SSL_CERT_FILE
    value: /etc/ssl/certs/corporate-ca-bundle.crt
  - name: NODE_EXTRA_CA_CERTS
    value: /etc/ssl/certs/corporate-ca-bundle.crt
```

| Variable | Used by |
|----------|---------|
| `AWS_CA_BUNDLE` | boto3, AWS SDK, AWS CLI |
| `REQUESTS_CA_BUNDLE` | Python `requests` library |
| `SSL_CERT_FILE` | Python `ssl` module, `httpx`, OpenSSL-based tools |
| `NODE_EXTRA_CA_CERTS` | Node.js (Glass UI backend) |

### Helm helper

Add a shared helper in `_helpers.tpl` so every service template gets the CA bundle without duplication:

```yaml
{{- define "fangorn.caBundleVolume" -}}
{{- if .Values.pki.caBundleConfigMap }}
- name: ca-bundle
  configMap:
    name: {{ .Values.pki.caBundleConfigMap }}
{{- end }}
{{- end }}

{{- define "fangorn.caBundleVolumeMount" -}}
{{- if .Values.pki.caBundleConfigMap }}
- name: ca-bundle
  mountPath: /etc/ssl/certs/corporate-ca-bundle.crt
  subPath: ca-bundle.crt
  readOnly: true
{{- end }}
{{- end }}

{{- define "fangorn.caBundleEnv" -}}
{{- if .Values.pki.caBundleConfigMap }}
- name: AWS_CA_BUNDLE
  value: /etc/ssl/certs/corporate-ca-bundle.crt
- name: REQUESTS_CA_BUNDLE
  value: /etc/ssl/certs/corporate-ca-bundle.crt
- name: SSL_CERT_FILE
  value: /etc/ssl/certs/corporate-ca-bundle.crt
- name: NODE_EXTRA_CA_CERTS
  value: /etc/ssl/certs/corporate-ca-bundle.crt
{{- end }}
{{- end }}
```

### Values

```yaml
pki:
  caBundleConfigMap: ""  # Set to "corporate-ca-bundle" to enable
```

Disabled by default for local dev. Enabled per-environment in cluster configs.

---

## Warden code changes

### New config fields

```python
# In WardenConfig
signing_cert_chain: str | None = Field(
    default=None,
    description="PEM-encoded X.509 certificate chain for the signing key",
)
```

### TokenSigner changes

```python
class TokenSigner:
    def __init__(
        self,
        private_key_pem: str | None = None,
        *,
        certificate_chain_pem: str | None = None,
        require_signing_key: bool = False,
    ) -> None:
        # ... existing key loading ...
        self._cert_chain = self._parse_cert_chain(certificate_chain_pem)

    def sign(self, ...) -> str:
        headers = {}
        if self._cert_chain:
            # x5c: base64-encoded DER certificates, leaf first
            headers["x5c"] = self._cert_chain
        return jwt.encode(claims, self._private_key, algorithm="ES256", headers=headers)
```

The `x5c` header embeds the certificate chain in the JWT. Verifiers can extract the public key from the leaf cert, verify the chain against the corporate CA, and then verify the JWT signature — all without calling Warden.

### JWKS endpoint

New route at `/api/v1/.well-known/jwks.json`:

```python
@router.get("/.well-known/jwks.json")
async def jwks(request: Request) -> dict:
    token_signer = request.app.state.token_signer
    # Return JWK Set with x5c if certificate chain is available
    return {"keys": [token_signer.jwk()]}
```

`TokenSigner.jwk()` returns the public key as a JWK object with:
- `kty`: `EC`
- `crv`: `P-256`
- `x`, `y`: public key coordinates
- `use`: `sig`
- `alg`: `ES256`
- `kid`: thumbprint of the public key (for key rotation)
- `x5c`: certificate chain (if available)

External systems can fetch this endpoint to verify execution tokens, same pattern as Keycloak's JWKS endpoint for identity tokens.

---

## Key rotation

Certificate issuance is a manual CSR submission to the external corporate PKI team. Rotation is an operational procedure, not automated.

### Rotation runbook

```
1. GENERATE    openssl ecparam -genkey -name prime256v1 -out new-key.pem
2. CREATE CSR  openssl req -new -key new-key.pem -out warden.csr \
                 -subj "/CN=warden.fangorn.internal/O=<Corp>"
3. SUBMIT      Send warden.csr to corporate PKI team, receive signed cert + chain
4. STORE       Update Secrets Manager with both active and previous keys:
                 signing_key         → new private key PEM
                 certificate_chain   → new cert chain PEM
                 previous_key        → old private key PEM (verification only)
                 previous_cert_chain → old cert chain PEM
5. SYNC        ExternalSecrets refreshInterval (1h) syncs to K8s Secret,
               or force sync: kubectl annotate es warden-signing-key force-sync=$(date +%s)
6. RESTART     Rolling restart of Warden pods to pick up new secret
7. DRAIN       Wait for outstanding tokens to expire (max 4 hours per TTL cap)
8. CLEANUP     Remove previous_key and previous_cert_chain from Secrets Manager
```

During the transition window (steps 5-7), both keys appear in the JWKS response. Warden signs new tokens with the active key and verifies tokens from either key. Verifiers match by `kid` (key ID thumbprint in JWT header).

### Planning for rotation cadence

Corporate PKI teams typically issue certificates with 1-2 year validity. The Secrets Manager secret should include an `expires_at` metadata field. A CloudWatch alarm or simple cron job can alert 30 days before expiry to trigger the CSR process.

### TokenSigner support

```python
class TokenSigner:
    def __init__(
        self,
        private_key_pem: str | None = None,
        *,
        certificate_chain_pem: str | None = None,
        previous_key_pem: str | None = None,
        previous_cert_chain_pem: str | None = None,
        require_signing_key: bool = False,
    ) -> None:
        # ... existing key loading ...
        self._cert_chain = self._parse_cert_chain(certificate_chain_pem)
        self._previous_key = (
            load_pem_private_key(previous_key_pem.encode(), password=None)
            if previous_key_pem
            else None
        )
        # kid = SHA-256 thumbprint of public key (first 8 hex chars)
        self._kid = self._compute_kid(self._public_key)

    def verify(self, token: str) -> dict:
        # Decode header to get kid, try matching key first, fall back to other
        ...

    def jwk_set(self) -> list[dict]:
        keys = [self._to_jwk(self._public_key, self._kid, self._cert_chain)]
        if self._previous_key:
            keys.append(
                self._to_jwk(
                    self._previous_key.public_key(),
                    self._prev_kid,
                    self._prev_cert_chain,
                )
            )
        return keys
```

### Secrets Manager structure during rotation

```
fangorn-{env}-warden-signing-key
├── signing_key:          "-----BEGIN EC PRIVATE KEY-----\n..."    (active)
├── certificate_chain:    "-----BEGIN CERTIFICATE-----\n..."       (active)
├── previous_key:         "-----BEGIN EC PRIVATE KEY-----\n..."    (draining)
└── previous_cert_chain:  "-----BEGIN CERTIFICATE-----\n..."       (draining)
```

The `previous_*` fields are only present during the rotation window and removed after drain.

---

## CDK changes

### Secrets Manager resource

Add to the platform stack (or a new `SecurityStack`):

```typescript
const wardenSigningKey = new secretsmanager.Secret(this, "WardenSigningKey", {
    secretName: resourceName(envConfig.name, "warden", "signing-key"),
    description: "Warden JWT signing key and X.509 certificate chain",
});
```

The actual key material is populated out-of-band (corporate CA issuance process), not generated by CDK. CDK creates the empty secret with the right name and IAM policies.

### IRSA policy

The existing ESO IRSA role already has `secretsmanager:GetSecretValue` on `fangorn-{env}-*`. No policy change needed.

---

## Migration path

| Phase | What | Breaking |
|-------|------|----------|
| 1. Infrastructure | CDK creates Secrets Manager entry, populate with self-signed cert for testing | No |
| 2. Helm | Add CA bundle helpers, signing key Secret/mount, `pki` values section | No (disabled by default) |
| 3. Warden code | Add `signing_cert_chain` config, `x5c` header support, JWKS endpoint, `kid` in tokens | No (all optional, backward-compatible) |
| 4. Enable per-env | Set `pki.caBundleConfigMap` and `warden.signingKey.secretName` in cluster configs | No (env-scoped) |
| 5. Corporate CA | Replace self-signed cert with corporate CA-issued cert | No (same format) |
| 6. Enforce | Set `WARDEN_REQUIRE_SIGNING_KEY=true` in production | Yes — blocks ephemeral keys |

---

## What this does not cover

- **mTLS between services**: Internal TLS is a separate concern. This design provides the trust infrastructure (CA bundle) that mTLS would build on, but does not introduce service mesh or per-pod TLS certificates.
- **Caller-type gating**: Still a separate token exchange gap (see `docs/known-issues.md`).
- **Identity token signing**: Keycloak/Cognito manage their own signing keys. This design only covers Warden execution tokens.
- **cert-manager automation**: cert-manager is deployed but this design uses ExternalSecrets for key distribution. A future iteration could use cert-manager's `Issuer` CRD with an ACM PCA or Vault backend to automate certificate renewal.

---

## Resolved decisions

1. **External corporate PKI**: CSR submitted to an external corporate PKI team (not ACM Private CA). Key rotation is a manual operational procedure.
2. **CA bundle is self-contained**: The corporate PKI bundle includes public CA signing, so it serves as a complete trust store. No concatenation with the system CA bundle required.

## Open questions

1. **Certificate validity period**: What validity period does the corporate PKI team issue? This determines how often the rotation runbook runs (typically annually or biannually).
2. **CSR subject requirements**: Does the corporate PKI team have specific `CN`, `O`, `OU`, or SAN requirements for the certificate subject?
3. **Signing key algorithm constraints**: This design assumes EC P-256 (ES256). Does the corporate PKI support EC key CSRs, or only RSA? If RSA-only, the execution token algorithm changes from ES256 to RS256 (which is slower but functionally equivalent).
4. **JWKS endpoint exposure**: Should the JWKS endpoint be accessible only within the cluster (via ClusterIP), or also externally via the Envoy Gateway route? External access enables third-party systems to verify tokens without pre-shared keys.
