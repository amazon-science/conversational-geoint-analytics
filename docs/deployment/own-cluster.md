# Installing on your own Kubernetes (k3s included)

This page installs Fangorn on a Kubernetes cluster you already run, such as a
single k3s node, from a registry you load with the release bundles. You install
it with plain `helm` and `kubectl` and your own values files. Nothing here needs
an AWS account of ours, and nothing reaches the public internet except AWS
itself (S3 and Bedrock).

Step 1 makes `~/fangorn`, writes your settings to `site/env.sh` and unpacks the
repository into it. Run every command from `~/fangorn`. Every step starts
with `source site/env.sh`, so a new shell can pick up at any step.

## Before you start

On a machine with internet access, build the release. `STAGE=all` builds the
lite profile this page installs. Add `PROFILE=full` to include the MLOps and
streaming images and operators. The source bundle needs a clean, tagged
checkout.

```bash
make bundle STAGE=all
make bundle STAGE=source
```

That writes these tarballs to `dist/`. Copy them to a directory the install
machine can read:

| Tarball | What it holds |
|---|---|
| `fangorn-python-prod-<version>.tar.gz`, `fangorn-ui-prod-<version>.tar.gz` | the platform's images |
| `fangorn-python-dev-<version>.tar.gz`, `fangorn-ui-dev-<version>.tar.gz` | the hot-reload images of `make dev`, which this page doesn't use |
| `fangorn-operators-<version>.tar.gz` | the operator images and charts |
| `fangorn-charts-<version>.tar.gz` | the Fangorn charts, `config/components.yaml` and `clusters/local` |
| `fangorn-dev-infra-<version>.tar.gz` | the evaluation database's PostgreSQL (CloudNativePG), Valkey and Keycloak images |
| `fangorn-dev-env-<version>.tar.gz` | a development container for building on a machine without internet access ([build-from-source.md](build-from-source.md)); this page doesn't use it |
| `fangorn-source-<version>.tar.gz` | this repository at the release tag: the scripts, the config files and the charts' sources |

You also need:

- k3s 1.32 or newer, started without Traefik. k3s's bundled Traefik holds
  ports 80 and 443 on every node, and on every k3s upgrade it puts its own copy
  of the Gateway API CRDs back over the ones Envoy Gateway needs; its chart has
  no setting to leave them out. Install k3s from its air-gap files: the `k3s` binary, the
  `k3s-airgap-images-amd64.tar.zst` images and the install script
  (`https://get.k3s.io`, saved as `install-k3s.sh`), all from the same k3s
  release. On the node:

  ```bash
  sudo mkdir -p /var/lib/rancher/k3s/agent/images
  sudo cp k3s-airgap-images-amd64.tar.zst /var/lib/rancher/k3s/agent/images/
  sudo install -m 755 k3s /usr/local/bin/k3s
  INSTALL_K3S_SKIP_DOWNLOAD=true INSTALL_K3S_EXEC="--disable=traefik" sh install-k3s.sh
  ```

  On a node that already runs k3s, add `disable: [traefik]` to
  `/etc/rancher/k3s/config.yaml` and restart k3s with
  `sudo systemctl restart k3s`.
- On the machine you install from: `kubectl` pointing at the cluster, `helm`
  3.16 or newer, `git`, `jq`, `yq` (mikefarah v4), `curl`, `openssl`, `skopeo`
  and `docker`. To change the code later, you also need `make` and Docker's
  Buildx plugin.
- An OCI registry (Artifactory, Harbor, ...) that you can push to, with a user
  the cluster can pull with.
- An S3 bucket, and AWS credentials that can read and write it and call Bedrock.

If your registry's certificate comes from a private CA, trust that CA in two
places. On the install machine, add it to the system store, which docker,
helm and skopeo all read, then restart docker:

```bash
sudo cp registry-ca.crt /usr/local/share/ca-certificates/
sudo update-ca-certificates
sudo systemctl restart docker
```

On each node, name it in `/etc/rancher/k3s/registries.yaml` and restart k3s:

```yaml
configs:
  "artifactory.example.com":
    tls:
      ca_file: /etc/rancher/k3s/registry-ca.crt
```

## 1. Unpack the release and write your settings

Every value in `site/env.sh` below is an example, so change each one to your
own. `VERSION` is the version in the bundles' names: the `<version>` of
`fangorn-source-<version>.tar.gz`.

```bash
mkdir -p ~/fangorn/site
cd ~/fangorn
cat > site/env.sh <<'EOF'
export ENV_NAME=acme                               # the name install.sh files the images under
export REGISTRY=artifactory.example.com/fangorn    # registry host and path
export REGISTRY_HOST=artifactory.example.com
export REGISTRY_USER=fangorn-pull
export VERSION=0.6.0                               # the release version in the bundle names
export BUNDLES=/media/transfer                     # the directory holding the bundles
export NODE_IP=10.0.0.10                           # the k3s node's address
export BUCKET=acme-fangorn
export AWS_REGION=us-east-1
export CHARTS="oci://$REGISTRY/fangorn-$ENV_NAME-helm"
export PULL_NAMESPACES="fangorn-gateway fangorn-infrastructure fangorn-platform fangorn-auth"
export AWS_NAMESPACES="fangorn-platform fangorn-auth"
# With features.mlops on (a PROFILE=full release), use these two instead:
# export PULL_NAMESPACES="fangorn-gateway fangorn-infrastructure fangorn-platform fangorn-auth fangorn-mlops"
# export AWS_NAMESPACES="fangorn-platform fangorn-auth fangorn-mlops"
EOF
source site/env.sh
mkdir -p ~/fangorn-src-"$VERSION"
tar -xzf "$BUNDLES/fangorn-source-$VERSION.tar.gz" -C ~/fangorn-src-"$VERSION"
git init -q
git fetch -q ~/fangorn-src-"$VERSION"/fangorn.bundle "refs/tags/v$VERSION:refs/tags/v$VERSION"
git checkout -q "v$VERSION"
```

`PULL_NAMESPACES` are the namespaces whose pods pull from your registry, and
`AWS_NAMESPACES` the ones whose pods call AWS. `fangorn-infrastructure` is in
both profiles: the operators run there (cert-manager, CloudNativePG, the Valkey
Operator and the OpenTelemetry, Grafana and Fluent Operators), and the Keycloak
Operator runs in `fangorn-auth`. This page doesn't install the observability
chart. If you add it, add `fangorn-observability` to both lists.

Put the registry password in a file, so it never appears on a command line.
Replace the placeholder with the real password:

```bash
source site/env.sh
umask 077
printf '%s' 'change-me' > site/registry-password
```

## 2. Load the registry

Log in once with each tool, then load every bundle. `install.sh` pushes the
images and charts and prints where each one went. It takes about 10 minutes
for a lite release.

```bash
source site/env.sh
docker login "$REGISTRY_HOST" -u "$REGISTRY_USER" --password-stdin < site/registry-password
helm registry login "$REGISTRY_HOST" -u "$REGISTRY_USER" --password-stdin < site/registry-password
skopeo login "$REGISTRY_HOST" -u "$REGISTRY_USER" --password-stdin < site/registry-password
bash packages/infrastructure/scripts/install.sh "$ENV_NAME" --bundle-dir "$BUNDLES" --registry "$REGISTRY" --files-dir site/operator-files
```

The first-party images land at `$REGISTRY/fangorn-$ENV_NAME-<image>`, tagged
`prod`, `latest` and `$VERSION`. Every other image lands under
`$REGISTRY/fangorn-$ENV_NAME/` at its upstream path, and the charts land in
`$CHARTS`. The Keycloak Operator ships as plain manifests rather than a chart,
so they land in `site/operator-files`, where step 7 reads them. If your
registry does not create repositories on push, create them first. Add
`--dry-run` to the `install.sh` command to print every push it would make
without pushing anything. Each image's destination, less its tag, is a
repository to create, and each chart goes to `$CHARTS/<chart name>`.

## 3. Create the namespaces

```bash
source site/env.sh
for ns in $PULL_NAMESPACES; do
  kubectl create namespace "$ns" --dry-run=client -o yaml | kubectl apply -f -
done
```

## 4. Create the pull secret

Every namespace that runs pods pulls from your registry with the
`registry-pull` Secret:

```bash
source site/env.sh
umask 077
auth="$(printf '%s:%s' "$REGISTRY_USER" "$(cat site/registry-password)" | base64 | tr -d '\n')"
printf '{"auths":{"%s":{"auth":"%s"}}}\n' "$REGISTRY_HOST" "$auth" > site/dockerconfig.json
for ns in $PULL_NAMESPACES; do
  kubectl create secret generic registry-pull -n "$ns" --type=kubernetes.io/dockerconfigjson \
    --from-file=.dockerconfigjson=site/dockerconfig.json \
    --dry-run=client -o yaml | kubectl apply -f -
done
```

To let the nodes pull instead, give k3s the registry's credentials under
`configs."<registry host>".auth` in `/etc/rancher/k3s/registries.yaml`, and
leave `imagePullSecrets` out of `site/global.yaml` in step 6. The charts and
the operator install then use no pull secret at all.

## 5. Give the pods AWS credentials

The pods reach S3 and Bedrock through an AWS `credential_process`: a helper
program that prints credentials as JSON. The helper and the AWS config that
names it go in the `aws-credential-process` Secret, which every pod mounts at
`/etc/fangorn/aws`. Whichever pod asks for credentials runs the helper, and the
pods that mount it include Keycloak and its PostgreSQL, whose images have no
Python. Write the helper in POSIX `sh`, or ship it as a static binary, so it
runs in every one of them. Run one of the two blocks below. Step 6 is the same
for both.

If your site has its own credential helper, use this block. The helper runs in
the pod, so it can read a file you mount or call your credential service, and
no key is stored in the cluster. Change the `cp` source to your helper's path:

```bash
source site/env.sh
cp /path/to/your-credential-helper site/credentials.sh
cat > site/aws-config <<EOF
[profile fangorn]
credential_process = /etc/fangorn/aws/credentials.sh
region = ${AWS_REGION}
EOF
for ns in $AWS_NAMESPACES; do
  kubectl create secret generic aws-credential-process -n "$ns" \
    --from-file=config=site/aws-config --from-file=credentials.sh=site/credentials.sh \
    --dry-run=client -o yaml | kubectl apply -f -
done
```

For an evaluation with an access key, use this block instead. Its helper prints
the key, so the key is stored in the Secret with it. Replace the two
placeholders with the real key:

```bash
source site/env.sh
umask 077
cat > site/credentials.sh <<'EOF'
#!/bin/sh
printf '{"Version": 1, "AccessKeyId": "%s", "SecretAccessKey": "%s"}\n' \
  'AKIAIOSFODNN7EXAMPLE' 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'
EOF
cat > site/aws-config <<EOF
[profile fangorn]
credential_process = /etc/fangorn/aws/credentials.sh
region = ${AWS_REGION}
EOF
for ns in $AWS_NAMESPACES; do
  kubectl create secret generic aws-credential-process -n "$ns" \
    --from-file=config=site/aws-config --from-file=credentials.sh=site/credentials.sh \
    --dry-run=client -o yaml | kubectl apply -f -
done
```

To change the helper or the key later, see
[Rotating the AWS credentials](#rotating-the-aws-credentials).
[configuration-reference.md](configuration-reference.md#using-credential_process-for-aws-credentials)
has the details of `credential_process`.

## 6. Write the values files

`site/global.yaml` is passed to every chart and to the operator install. It
names your registry and the pull secret, mounts the AWS config, and states the
profile and the connectors, so every chart and the operator install agree on
what runs. Run the heredocs of this step once. After the first install, edit
the files in place ([Changing a setting](#changing-a-setting)). The heredoc
copies the registry from `site/env.sh` into `global.imageRegistry` once, so a
later change to one needs the same change to the other
([Changing the registry](#changing-the-registry)):

```bash
source site/env.sh
cat > site/global.yaml <<EOF
global:
  imageRegistry: ${REGISTRY}/fangorn-${ENV_NAME}
  imagePullSecrets:
    - name: registry-pull
  extraVolumes:
    - name: aws-config
      secret:
        secretName: aws-credential-process
        items:
          - key: config
            path: config
            mode: 0644
          - key: credentials.sh
            path: credentials.sh
            mode: 0755
  extraVolumeMounts:
    - name: aws-config
      mountPath: /etc/fangorn/aws
      readOnly: true
  extraEnv:
    - name: AWS_CONFIG_FILE
      value: /etc/fangorn/aws/config
    - name: AWS_PROFILE
      value: fangorn
features:
  mlops: {enabled: false}
  streaming: {enabled: false}
connectors:
  externalDataEnabled: false
EOF
```

The `items` set each file's mode. The python services run as uid 1000 with no
`fsGroup`, and the mounted files belong to root, so the helper needs 0755 to
run and the config 0644 to be read. A file your helper needs beyond these two
goes in `items` too. The pod mounts only the keys `items` lists, and won't
start if the Secret lacks one of them.

With a full release, set `features.mlops` on and use the second pair of
namespace lists in `site/env.sh`. Streaming needs two more switches beside
`features.streaming`, and the tables for Spark to compact, in
`site/fangorn.values.yaml`:

```yaml
flinkStreaming:
  enabled: true
sparkCompaction:
  enabled: true
  tables: <namespace>.<table>,<namespace>.<table>
```

Without the two switches, the operator install skips the Flink and Spark
operators and the chart installs no streaming jobs. With `tables` empty, the
Spark jobs run but compact nothing. Spark reads S3 with step 5's AWS config, as
the other pods do. For a bucket on an S3-compatible store, set
`objectStorage.endpoint` to the store's URL, and Spark then addresses the
bucket by path (`http://host/bucket`).

To add MLOps or streaming to a lite install later, put the full release's
bundles in `$BUNDLES`, change the files as above, and run steps 2 to 12 again.

`site/fangorn.values.yaml` holds what the platform needs, written out for the
evaluation database (the `fangorn-data` chart) and Keycloak of step 8. The sign-in values are the ones
`make dev` uses in `clusters/local/values.yaml`. The pods reach Keycloak at its
in-cluster Service (`url`), and the browser reaches it at
`http://localhost:8080` (`issuerUrl`) through the tunnel of step 11.

```bash
source site/env.sh
cat > site/fangorn.values.yaml <<EOF
externalAuth:
  provider: keycloak
  keycloak:
    url: http://fangorn-auth-keycloak.fangorn-auth.svc.cluster.local:8080
    issuerUrl: http://localhost:8080
    realm: fangorn
    clientId: fangorn-ui
cors:
  externalOrigin: http://localhost:3000
database:
  superuserSecretName: fangorn-db-superuser
  host: fangorn-data-postgresql.fangorn-platform.svc.cluster.local
  port: 5432
  name: fangorn
dbInit:
  enabled: true
valkey:
  mode: "off"
  url: redis://fangorn-data-valkey:6379
objectStorage:
  bucket: ${BUCKET}
  region: ${AWS_REGION}
icebergStorage:
  enabled: true
  secretName: xylem-db-credentials
  secretKey: POSTGRES_DSN
ui:
  env:
    BETTER_AUTH_URL: http://localhost:3000
    NEXT_PUBLIC_APP_URL: http://localhost:3000
    WARDEN_SERVICE_TOKEN_URL: http://fangorn-auth-keycloak.fangorn-auth.svc.cluster.local:8080/realms/fangorn/protocol/openid-connect/token
EOF
```

`site/gateway.values.yaml` gives the gateway a `LoadBalancer` Service, which
k3s's ServiceLB binds to port 3000 on every node. The charts derive every image,
the Envoy proxy's included, from `global.imageRegistry`:

```bash
source site/env.sh
cat > site/gateway.values.yaml <<EOF
envoyService:
  type: LoadBalancer
EOF
```

## 7. Install the operators

```bash
source site/env.sh
export OPERATOR_FILES_DIR="$PWD/site/operator-files"
MODE=local bash packages/infrastructure/scripts/install-operators.sh \
  --values packages/infrastructure/config/components.yaml \
  --values site/global.yaml --values site/fangorn.values.yaml
```

The operator install reads the files the platform chart gets in step 10, in
the same order, and takes from them the registry, the pull secret and which
operators to install. The lite profile installs Envoy Gateway, cert-manager,
the operators step 8's charts need (CloudNativePG, the Valkey Operator and the
Keycloak Operator, from `OPERATOR_FILES_DIR`) and the OpenTelemetry, Grafana
and Fluent Operators. `make dev` runs the same script with `clusters/local`'s
files. It stops before it
installs anything if the pull secret is missing from a namespace it needs, or
if a setting in the files is not `true` or `false`. If k3s's Traefik is still
running, it warns and goes on; see
[Troubleshooting](#the-operator-install-warns-about-traefik).

## 8. Install the evaluation database and Keycloak

> These two are for evaluation only. PostgreSQL runs with the password
> `postgres` and fixed per-service passwords. Keycloak's admin is `admin`/`admin`,
> its realm has fixed client secrets and the test users `analyst`/`analyst` and
> `admin`/`admin`, and it only accepts sign-ins from `http://localhost`. To use
> your own database, skip `fangorn-data` and create the `fangorn-db-superuser`
> Secret with key `POSTGRES_DSN` (a superuser DSN for your server) in
> `fangorn-platform`, then set `database.host` and `database.name` in step 6
> to your server. To use your own OpenID Connect provider, skip `fangorn-auth`,
> set `externalAuth.keycloak.*` in step 6 to your provider, and put your
> client's secrets in step 9.

```bash
source site/env.sh
helm upgrade --install fangorn-data "$CHARTS/fangorn-data" --version "$VERSION" \
  -n fangorn-platform -f site/global.yaml --wait
helm upgrade --install fangorn-auth "$CHARTS/fangorn-auth" --version "$VERSION" \
  -n fangorn-auth -f site/global.yaml \
  --set service.type=LoadBalancer --set service.port=8080 \
  --set keycloak.hostname=http://localhost:8080 --wait --timeout 10m
```

`fangorn-data` is a CloudNativePG Cluster and a ValkeyCluster, and
`fangorn-auth` a Keycloak and its own CloudNativePG Cluster, run by the
operators of step 7; each operand image comes from `global.imageRegistry` at
its pinned tag. Keycloak serves on port 8080 of every node and names
`http://localhost:8080` as the issuer in its tokens, as under `make dev`.

## 9. Create the platform's sign-in Secret

The UI and Warden read their client secrets and the session-signing key from
`fangorn-auth-secrets`. The two client secrets are the evaluation realm's
fixed ones. The signing key is made once and kept, so an upgrade keeps everyone
signed in:

```bash
source site/env.sh
[ -f site/jwt-secret ] || (umask 077 && openssl rand -hex 32 | tr -d '\n' > site/jwt-secret)
kubectl create secret generic fangorn-auth-secrets -n fangorn-platform \
  --from-literal=KEYCLOAK_CLIENT_SECRET=fangorn-ui-secret \
  --from-literal=WARDEN_SERVICE_CLIENT_SECRET=fangorn-api-secret \
  --from-literal=COGNITO_MACHINE_CLIENT_SECRET=fangorn-api-secret \
  --from-file=JWT_SECRET=site/jwt-secret \
  --dry-run=client -o yaml | kubectl apply -f -
```

## 10. Install the platform

```bash
source site/env.sh
helm upgrade --install fangorn "$CHARTS/fangorn" --version "$VERSION" \
  -n fangorn-platform -f packages/infrastructure/config/components.yaml \
  -f site/global.yaml -f site/fangorn.values.yaml --wait --timeout 20m
```

`--wait` returns once every pod is ready, usually within a few minutes.

## 11. Install the gateway and reach the UI

```bash
source site/env.sh
helm upgrade --install fangorn-gateway "$CHARTS/fangorn-gateway" --version "$VERSION" \
  -n fangorn-gateway -f packages/infrastructure/config/components.yaml \
  -f site/global.yaml -f site/gateway.values.yaml --wait
```

The evaluation Keycloak accepts sign-ins only from `http://localhost`, so the
browser reaches both the UI and Keycloak through a tunnel. On the machine with
the browser, with the node's address in place of `$NODE_IP`, run:

```bash
ssh -N -L 3000:"$NODE_IP":3000 -L 8080:"$NODE_IP":8080 <user>@"$NODE_IP"
```

Any host that can reach the node works as the SSH target. Then browse to
`http://localhost:3000`. With your own identity provider, use the address its
redirect URIs allow instead, such as `http://$NODE_IP:3000` or a load balancer
of your own.

## 12. Register the servers and datasets, and set the LLM policy

These scripts talk to the platform through the gateway and to Keycloak, both of
which listen on the node:

```bash
source site/env.sh
export FANGORN_GATEWAY_URL="http://$NODE_IP:3000"
export KEYCLOAK_URL="http://$NODE_IP:8080"
bash packages/infrastructure/scripts/register-servers.sh
bash packages/infrastructure/scripts/register-datasets.sh
AWS_DEFAULT_REGION="$AWS_REGION" bash packages/infrastructure/scripts/configure-llm-policy.sh
```

## 13. Verify

```bash
source site/env.sh
kubectl get pods -A --no-headers | grep -v Running | grep -v Completed
curl -fsS "http://$NODE_IP:3000/xylem/health"
```

The first command prints nothing when every pod is up. Then sign in at
`http://localhost:3000` as `analyst`/`analyst` and ask the chat a question.

## Making changes

### Changing the code

To change the platform's own code, rebuild the `python` or `ui` image on the
one we shipped, push it to your registry and roll out its tag.
[Rebuilding on the shipped image](build-from-source.md#rebuilding-on-the-shipped-image)
has the steps, and its first case is a cluster installed from this page.

### Changing a setting

After the first install, edit the files in `site/` in place, by hand or with
`yq -i`, then run each step that reads them again. Don't run step 6's heredocs
again: each writes its file from scratch and drops what you have added since.
For example, to give every container one more environment variable:

```bash
yq -i '.global.extraEnv += [{"name": "SITE_LABEL", "value": "acme"}]' site/global.yaml
```

The steps that read each file:

| File | Steps to run again |
|---|---|
| `site/global.yaml` | 7, 8, 10 and 11 |
| `site/fangorn.values.yaml` | 7 and 10 |
| `site/gateway.values.yaml` | 11 |

Put each change in one of these files, not in a new one. A `helm upgrade`
takes its values only from the files it is given and the chart's defaults, so
a setting in a file that a later run leaves out goes back to its default. Only
the platform chart reads `global.pythonImageTag` and `global.uiImageTag`, so a
new image tag needs step 10 alone.

### Changing the registry

The registry is named in two places: `REGISTRY` and `REGISTRY_HOST` in
`site/env.sh`, which `install.sh` pushes to and `helm` installs the charts
from, and `global.imageRegistry` in `site/global.yaml`, which the pods pull
from. Change both, and `site/registry-password` if the password differs. Then
run step 2 to log in and load the new registry, step 4 to make its pull secret,
and steps 7, 8, 10 and 11 again.

### Rotating the AWS credentials

Run your block of step 5 again with the new helper or key. Then restart the
pods that hold the old credentials:

```bash
source site/env.sh
for ns in $AWS_NAMESPACES; do
  kubectl rollout restart deployment -n "$ns"
done
kubectl delete pod -n fangorn-auth -l app=keycloak
```

Keycloak runs under the Keycloak Operator, not as a Deployment, so the last
line deletes its pod and the operator starts a new one. Kubernetes updates the
mounted files within a minute or two, but a running
service keeps the credentials it already has until they expire, and an access
key never does. A Job reads the new files on its next run.

## Upgrading

Set `VERSION` in `site/env.sh` to the new release and put its bundles in
`$BUNDLES`. Then switch the repository to the new release's tag before you run
any script, and load the new bundles:

```bash
source site/env.sh
mkdir -p ~/fangorn-src-"$VERSION"
tar -xzf "$BUNDLES/fangorn-source-$VERSION.tar.gz" -C ~/fangorn-src-"$VERSION"
git fetch -q ~/fangorn-src-"$VERSION"/fangorn.bundle "refs/tags/v$VERSION:refs/tags/v$VERSION"
git checkout -q "v$VERSION"
bash packages/infrastructure/scripts/install.sh "$ENV_NAME" --bundle-dir "$BUNDLES" --registry "$REGISTRY"
```

`site/` is not part of the repository, so the checkout leaves it as it is.

If you rebuilt an image and set `global.pythonImageTag` or `global.uiImageTag`,
rebuild it on the new release now and change the tag, as in
[Carrying a change to a new release](build-from-source.md#carrying-a-change-to-a-new-release).
Every other image follows the chart's version, but a tag you set survives the
upgrade and keeps running the old code. No check warns you about it.

Then run steps 7 to 12 again with the same files:

- Step 8 upgrades the evaluation database and Keycloak to the new release's
  charts. Their data is on volumes, which the upgrade keeps. Skip it if you
  skipped it at install.
- Step 12 registers the new release's servers. It adds new ones, updates the
  others and removes any the release dropped, and it leaves the LLM policy as
  it is.

Steps 3 to 6 need no second run, because an upgrade keeps their namespaces,
Secrets and files.

## Troubleshooting

### A pod is in `ImagePullBackOff`

Read the image it wants and the error:

```bash
kubectl describe pod -n <namespace> <pod> | grep -A3 -i 'image'
skopeo inspect "docker://<the image ref>"
kubectl get secret registry-pull -n <namespace>
```

The ref must be one `install.sh` printed in step 2, and the namespace needs its
own copy of `registry-pull`. A ref on `docker.io`, `quay.io` or `ghcr.io` is
a value that is not set: an image the release does not mirror for that chart.
A `401 Unauthorized` means the secret's user or password is wrong. Correct
`REGISTRY_USER` in `site/env.sh` or the password in `site/registry-password`,
then run step 4 again.

### Pods log `NoCredentialsError`, `CredentialRetrievalError` or `Unable to locate credentials`

`CredentialRetrievalError: Error when retrieving credentials from
custom-process` means the helper ran and failed; what it wrote to stderr
follows that text. The other two mean boto3 found no credentials at all.
Check, in the failing pod:

```bash
kubectl exec -n fangorn-platform deploy/<deployment> -- env | grep AWS_
kubectl exec -n fangorn-platform deploy/<deployment> -- ls -lL /etc/fangorn/aws
kubectl exec -n fangorn-platform deploy/<deployment> -- /etc/fangorn/aws/credentials.sh | jq 'keys, .Version'
```

`AWS_CONFIG_FILE` and `AWS_PROFILE` must be set, and `ls -lL` must show
`credentials.sh` as `-rwxr-xr-x` and `config` as `-rw-r--r--`. The helper must
run in that pod's image, so a script whose interpreter the image lacks fails
there. The helper prints
live credentials, so the last command shows only
their key names and `Version`. The keys must include `AccessKeyId` and
`SecretAccessKey`, and `Version` must be 1. boto3 reports which source it
used: `python -c "import boto3; print(boto3.Session().get_credentials().method)"`
must print `custom-process`. Each pod's NetworkPolicy, in
`packages/infrastructure/helm/fangorn/templates/`, limits its egress. Every pod
that signs AWS calls may reach the instance-metadata addresses on TCP 80
(`fangorn.awsCredentialEgress`). Not every one may reach TCP 443: with
`scriptScheduler.enabled`, the `script-scheduler` pod may not, so a helper that
calls an HTTPS endpoint fails there.

### The operator install warns about Traefik

k3s's bundled Traefik is still running. It holds ports 80 and 443 on every
node, so a `LoadBalancer` gateway on those ports cannot bind them, and each k3s
upgrade puts its Gateway API CRDs back over Envoy Gateway's. Turn Traefik off,
then run step 7 again. If `/etc/rancher/k3s/config.yaml` already has a
`disable:` list, add `traefik` to it instead of appending a second one:

```bash
echo 'disable: [traefik]' | sudo tee -a /etc/rancher/k3s/config.yaml
sudo systemctl restart k3s
```

### The `envoy` Service's `svclb` pod stays `Pending`

k3s's ServiceLB cannot bind a port that another `LoadBalancer` Service already
holds, usually Traefik's 80 and 443 or Keycloak's 8080:

```bash
kubectl get svc -A | grep LoadBalancer
kubectl get pods -n kube-system | grep svclb
```

On k3s 1.33 the `envoy` Service keeps its address while its `svclb` pod is
`Pending`, so look at the pod, not the address. The pod's event says it
"didn't have free ports for the requested pod ports" but not which port. Find
the port in the `PORT(S)` column of the first command, on another
`LoadBalancer` Service.
