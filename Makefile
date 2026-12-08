# Fangorn Makefile
# Local development with k3s
# Multi-namespace architecture:
#   - fangorn-auth: Keycloak + PostgreSQL (CloudNativePG) (identity)
#   - fangorn-platform: All Fangorn services
#   - fangorn-mlops: KServe (model serving)
#   - fangorn-observability: OTEL Collector, Tempo, Grafana (optional)

# Namespace definitions
NS_AUTH := fangorn-auth
# The labels the Keycloak Operator puts on the pods of the fangorn-auth-keycloak
# Keycloak CR (helm/auth) — what helm/auth's alias Service selects on.
KEYCLOAK_POD_LABELS := app=keycloak,app.kubernetes.io/instance=fangorn-auth-keycloak
NS_PLATFORM := fangorn-platform
NS_MLOPS := fangorn-mlops
NS_OBSERVABILITY := fangorn-observability
NS_GATEWAY := fangorn-gateway
NS_INFRASTRUCTURE := fangorn-infrastructure

# .env placeholder bucket name; hoisted so detect-secrets' entropy check can be
# allowlisted here (a comment can't follow a backslash-continued recipe line).
S3_BUCKET_PLACEHOLDER := fangorn-dev-local-CHANGE-ME# pragma: allowlist secret

# =============================================================================
# Help (auto-generated from `## ` docstrings + `## section: <name>` markers)
# =============================================================================
# Convention:
#   target: ## description           — appears in `make help`
#   ## section: Section Name          — start a new section in `make help`

.PHONY: help
help: ## Show this help, grouped by section
	@awk 'BEGIN { current = "Other" } \
		/^## section:[[:space:]]*/ { \
			current = $$0; \
			sub(/^## section:[[:space:]]*/, "", current); \
			if (!seen[current]++) order[++n] = current; \
			next; \
		} \
		/^[a-zA-Z_][a-zA-Z0-9_%-]*:.*## / { \
			split($$0, a, ":.*## "); \
			if (!seen[current]++) order[++n] = current; \
			rows[current] = rows[current] sprintf("  \033[36m%-22s\033[0m %s\n", a[1], a[2]); \
		} \
		END { \
			for (i = 1; i <= n; i++) { \
				s = order[i]; \
				if (rows[s] == "") continue; \
				printf "\n\033[1m%s\033[0m\n", s; \
				printf "%s", rows[s]; \
			} \
		}' Makefile

# =============================================================================
# Prerequisites
# =============================================================================

# Every local-only target that mutates the current cluster depends on
# k8s-check, and require-local-k3s.sh refuses anything that is not a local k3s,
# judged from the cluster itself (server gitVersion, node providerIDs, loopback
# API server) rather than from the context name. A remote k3s needs the opt-in
# FANGORN_ALLOW_REMOTE_K3S=true. AWS targets (TARGET=<env>) never use it.
#
# The guard does its own context and reachability checks, so the recipe makes
# no kubectl calls of its own.
.PHONY: k8s-check
k8s-check:
	@./packages/infrastructure/scripts/require-local-k3s.sh

## section: Infrastructure (k3s operators — Envoy, cert-manager, KServe, Flink, Spark, CloudNativePG, Keycloak, Valkey, OpenTelemetry, Grafana, Fluent)

# =============================================================================
# Infrastructure (operator install)
# =============================================================================
# Cluster operators (Envoy Gateway, cert-manager, KServe, Flink, Spark,
# CloudNativePG, Keycloak, Valkey, OpenTelemetry, Grafana, Fluent) are
# installed by packages/infrastructure/scripts/install-operators.sh — same
# script used by AWS deploys, branched by MODE. Versions live in
# operator-versions.env. Edit one place to bump a chart.
# =============================================================================

include packages/infrastructure/operator-versions.env

.PHONY: infrastructure
infrastructure: k8s-check ## Install cluster infrastructure operators (local k3s)
	@MODE=local ./packages/infrastructure/scripts/apply-cluster-config.sh infra
	@MODE=local ./packages/infrastructure/scripts/install-operators.sh

## section: Build (Docker images for local + ECR push)

# =============================================================================
# Build
# =============================================================================

# Auto-import dev images into the local k3s node when the active kubectl context
# points at a local cluster: its API server is on loopback. Context names are
# chosen per machine, so they are not a reliable signal. AWS / EKS contexts
# (remote API servers) are skipped — those pull from ECR. Override with
# IMPORT_TO_K3S=true|false explicitly if the detection is wrong.
#
# Skipping the import on a local cluster leaves it running stale :dev images
# (or ImagePullBackOff against docker.io for images it never had).
IMPORT_TO_K3S ?= $(shell kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}' 2>/dev/null | grep -qE '^https?://(127\.[0-9.]+|localhost|0\.0\.0\.0|\[::1\])(:|/|$$)' && echo true || echo false)

# The import itself (runtime detection, skip on a Docker-runtime node, failing
# the build when a containerd import fails) is import-k3s-image.sh.
define import-to-k3s
	@IMPORT_TO_K3S="$(IMPORT_TO_K3S)" ./packages/infrastructure/scripts/import-k3s-image.sh $(1)
endef

.PHONY: uv-sync
uv-sync: ## Ensure all workspace packages are installed
	@uv sync --all-packages --all-groups

.PHONY: npm-install
npm-install: ## Ensure all npm workspace dependencies are installed
	@npm install

.PHONY: codegen-types
codegen-types: uv-sync npm-install ## Generate TypeScript types from Pydantic models via OpenAPI
	uv run python scripts/generate-openapi-schema.py
	uv run python scripts/generate-entmoot-openapi-schema.py
	cd packages/ui/core && npm run codegen

.PHONY: build build-dev build-python-dev build-ui-dev build-flink-dev build-predictor build-prod build-python-prod build-ui-prod
.PHONY: build-python-base build-ui-base build-base fetch-build-inputs
build: build-dev ## Build all dev images
	@echo "✓ All dev images built"

# ---------------------------------------------------------------------------
# Base images — deps-only, rebuild when lockfiles change (~10 min first time,
# then cached locally via Docker layer cache). Run once, then iterate fast.
# ---------------------------------------------------------------------------

# The python and ui docker builds below pass the package sources from
# packages/infrastructure/docker/build-sources.local.env (none → public defaults).
SOURCE_ARGS = args=$$(sh packages/infrastructure/scripts/build-sources-args.sh) &&

fetch-build-inputs: ## Download the image build inputs no package mirror serves (DuckDB extensions)
	sh packages/infrastructure/scripts/fetch-build-inputs.sh

build-base: build-python-base build-ui-base ## Build all base images (deps only)
	@echo "✓ Base images built (fangorn-python-base:local, fangorn-ui-base:local)"

build-python-base: fetch-build-inputs ## Build Python base image (system deps + third-party packages)
	@echo "Building Python base image (deps only — slow first time, cached after)..."
	$(SOURCE_ARGS) docker build $$args -t fangorn-python-base:local \
		-f packages/infrastructure/docker/python/Dockerfile.base .

build-ui-base: ## Build UI base image (Node.js + node_modules)
	@echo "Building UI base image (deps only — slow first time, cached after)..."
	$(SOURCE_ARGS) docker build $$args -t fangorn-ui-base:local \
		-f packages/infrastructure/docker/ui/Dockerfile.base .

# ---------------------------------------------------------------------------
# Dev images — workspace code on top of base images (fast: ~30s)
# ---------------------------------------------------------------------------

build-dev: build-python-dev build-ui-dev build-flink-dev build-predictor
	@echo "✓ Dev images built (fangorn-python:dev, fangorn-ui:dev, fangorn-flink:dev, fangorn-predictor:dev)"

build-python-dev: build-python-base
	@echo "Building Python dev image (with hot reload support)..."
	$(SOURCE_ARGS) docker build $$args --target dev -t fangorn-python:dev \
		--build-arg BASE_IMAGE=fangorn-python-base:local \
		-f packages/infrastructure/docker/python/Dockerfile .
	$(call import-to-k3s,fangorn-python:dev)

build-flink-dev:
	@echo "Building Flink dev image (streaming Iceberg ingest)..."
	docker build --target dev -t fangorn-flink:dev \
		-f packages/infrastructure/docker/flink/Dockerfile .
	$(call import-to-k3s,fangorn-flink:dev)

build-predictor: ## Build lightweight predictor image for ml.deploy() endpoints
	@echo "Building predictor image (slim Python + kserve + scientific stack)..."
	docker build -t fangorn-predictor:dev \
		-f packages/infrastructure/docker/predictor/Dockerfile .
	$(call import-to-k3s,fangorn-predictor:dev)

build-ui-dev: build-ui-base codegen-types
	@echo "Building UI dev image (Next.js dev server with HMR)..."
	$(SOURCE_ARGS) docker build $$args --target dev -t fangorn-ui:dev \
		--build-arg BASE_IMAGE=fangorn-ui-base:local \
		-f packages/infrastructure/docker/ui/Dockerfile .
	$(call import-to-k3s,fangorn-ui:dev)

# ---------------------------------------------------------------------------
# Third-party images Fangorn patches (packages/infrastructure/docker/third-party/,
# see operator-images.manifest). Each is tagged with the upstream reference it
# replaces, so a local k3s runs it in place of the upstream image. A registry
# gets it under its ship tag instead (`make print-ship-tag IMAGE=<name>`).
# THIRD_PARTY_IMAGES names some of them; empty builds every one.
# ---------------------------------------------------------------------------

.PHONY: print-ship-tag
print-ship-tag: ## Print the tag a registry has IMAGE (an operator-images.manifest name) under
	@bash -c 'set -e; . packages/infrastructure/operator-versions.env; \
		. packages/infrastructure/scripts/_manifest-lib.sh; image_ship_tag "$$1"' _ "$(IMAGE)"

THIRD_PARTY_IMAGES ?=

.PHONY: build-third-party
build-third-party: ## Build the patched third-party images and import them to a local k3s
	@refs=$$(bash packages/infrastructure/scripts/build-third-party-images.sh $(THIRD_PARTY_IMAGES)) && \
	for ref in $$refs; do \
		if [ "$(IMPORT_TO_K3S)" = "true" ]; then \
			docker save $$ref | sudo /usr/local/bin/k3s ctr images import -; \
			echo "✓ $$ref imported to k3s"; \
		else \
			echo "Skipping k3s import for $$ref (IMPORT_TO_K3S=false)"; \
		fi; \
	done

# ---------------------------------------------------------------------------
# Production images
# ---------------------------------------------------------------------------

build-prod: build-python-prod build-ui-prod ## Build production images
	@echo "✓ Production images built (fangorn-python:latest, fangorn-ui:latest)"

build-python-prod: build-python-base
	@echo "Building Python production image..."
	$(SOURCE_ARGS) docker build $$args --target prod -t fangorn-python:latest \
		--build-arg BASE_IMAGE=fangorn-python-base:local \
		-f packages/infrastructure/docker/python/Dockerfile .
	$(call import-to-k3s,fangorn-python:latest)

build-ui-prod: build-ui-base codegen-types
	@echo "Building UI production image..."
	$(SOURCE_ARGS) docker build $$args --target prod -t fangorn-ui:latest \
		--build-arg BASE_IMAGE=fangorn-ui-base:local \
		-f packages/infrastructure/docker/ui/Dockerfile .
	$(call import-to-k3s,fangorn-ui:latest)

## section: Deploy (local k3s — `make dev` is the typical entry point)

# =============================================================================
# Deploy
# =============================================================================

.PHONY: deploy-ui-prod dev-ui-dev dev-infra dev-auth dev-platform dev-mlops dev-gateway dev-observability deploy-observability dev redeploy

deploy-ui-prod: k8s-check build-ui-prod ## Build and deploy production UI into local cluster
	@echo "Deploying production UI (standalone build, no hot-reload)..."
	@. ./.env && \
	helm upgrade --install fangorn packages/infrastructure/helm/fangorn \
			--namespace $(NS_PLATFORM) \
			--reset-then-reuse-values \
			-f packages/infrastructure/config/components.yaml \
			--set ui.image.tag=latest \
			--set ui.hotReload.enabled=false \
			--set ui.port=3000 \
			--set ui.env.FANGORN_LOCAL_DEV=true \
			--timeout 3m
	kubectl rollout restart -n $(NS_PLATFORM) deployment/fangorn-ui
	kubectl rollout status -n $(NS_PLATFORM) deployment/fangorn-ui --timeout=120s
	@echo "✓ Production UI deployed — http://localhost:3000"

dev-ui-dev: k8s-check build-ui-dev ## Switch UI back to dev mode (HMR hot-reload)
	@echo "Switching UI back to dev mode (hot-reload)..."
	@. ./.env && \
	helm upgrade --install fangorn packages/infrastructure/helm/fangorn \
			--namespace $(NS_PLATFORM) \
			--reset-then-reuse-values \
			-f packages/infrastructure/config/components.yaml \
			--set ui.image.tag=dev \
			--set ui.hotReload.enabled=true \
			--set ui.port=3000 \
			--set global.hostSourcePath=$(PWD) \
			--timeout 3m
	kubectl rollout restart -n $(NS_PLATFORM) deployment/fangorn-ui
	kubectl rollout status -n $(NS_PLATFORM) deployment/fangorn-ui --timeout=120s
	@echo "✓ Dev UI deployed with HMR — http://localhost:3000"

# PostgreSQL (a CloudNativePG Cluster) and Valkey (a valkey-operator
# ValkeyCluster) — operators installed by `make infrastructure`. The script
# waits for both CRs to be Ready: db-init runs as a pre-install hook of the
# fangorn release that follows and must find the primary accepting connections.
dev-infra: k8s-check ## Deploy local data services (fangorn-data: PostgreSQL via CloudNativePG, Valkey via valkey-operator)
	@MODE=local ./packages/infrastructure/scripts/helm-deploy-data.sh

dev-auth: k8s-check ## Deploy auth stack (Keycloak)
	@echo "Deploying auth stack to $(NS_AUTH) namespace..."
	MODE=local ./packages/infrastructure/scripts/helm-deploy-auth.sh
	@echo "✓ Auth stack deployed to $(NS_AUTH)"

dev-platform: k8s-check ## Deploy platform stack
	@MODE=local ./packages/infrastructure/scripts/helm-deploy-fangorn.sh

dev-mlops: k8s-check ## Deploy platform with the MLOps stack on (build predictor image, enable features.mlops, register servers)
	@$(MAKE) build-predictor
	@EXTRA_HELM_SET="features.mlops.enabled=true" $(MAKE) dev-platform
	@$(MAKE) register-servers

dev-gateway: k8s-check ## Deploy gateway resources (Gateway + HTTPRoutes)
	@MODE=local ./packages/infrastructure/scripts/helm-deploy-gateway.sh

dev-observability: k8s-check ## Deploy observability stack
	@MODE=local ./packages/infrastructure/scripts/helm-deploy-observability.sh
	@echo "  Grafana: http://localhost:3000/grafana (via gateway)"
	@echo "  To enable tracing, redeploy platform with: --set observability.enabled=true"

.env-check:
	@if [ ! -f .env ]; then \
		echo "ERROR: .env not found. Run 'make setup-env' first to create it from the template,"; \
		echo "       then edit .env to set S3_BUCKET and AWS credentials."; \
		exit 1; \
	fi
	@if grep -q "S3_BUCKET=$(S3_BUCKET_PLACEHOLDER)" .env 2>/dev/null; then \
		echo "ERROR: .env still has the placeholder S3_BUCKET. Edit .env and set a real bucket name."; \
		echo "       Create one with: aws s3 mb s3://fangorn-dev-local-\$$USER"; \
		exit 1; \
	fi

dev: .env-check k8s-check aws-secret keplr-secret litellm-secret codegen-types infrastructure dev-infra dev-auth dev-observability dev-platform dev-gateway ## Start full development environment
	@echo "Waiting for platform pods to be ready..."
	@kubectl wait --for=condition=ready pod -l app.kubernetes.io/instance=fangorn -n $(NS_PLATFORM) --timeout=180s || true
	@kubectl wait --for=condition=Ready cluster/fangorn-pg -n $(NS_PLATFORM) --timeout=300s
	@kubectl wait --for=condition=Ready valkeycluster/fangorn-valkey -n $(NS_PLATFORM) --timeout=300s
	@kubectl wait --for=condition=ready pod -l $(KEYCLOAK_POD_LABELS) -n $(NS_AUTH) --timeout=180s
	@$(MAKE) port-forward
	@$(MAKE) register-servers
	@$(MAKE) register-datasets
	@$(MAKE) configure-llm-policy
	@echo ""
	@echo "=============================================="
	@echo "✓ Full development environment ready"
	@echo "=============================================="
	@echo "  UI:       http://localhost:3000/"
	@echo "  Keycloak: http://localhost:8080"
	@echo "  Demo users: analyst/analyst, admin/admin"

redeploy: k8s-check clean dev ## Clean redeploy (delete + deploy)

## section: Diagnostics & Operations

# =============================================================================
# Operations
# =============================================================================

.PHONY: status gateway-status logs watch port-forward stop-port-forward restart register-servers register-servers-job register-datasets

status: ## Show pod status across all namespaces
	@for NS_LABEL in "Auth:$(NS_AUTH)" "Platform:$(NS_PLATFORM)" "MLOps:$(NS_MLOPS)" "Gateway:$(NS_GATEWAY)"; do \
		NS_NAME=$${NS_LABEL%%:*}; NS=$${NS_LABEL#*:}; \
		echo "=== $$NS_NAME ($$NS) ==="; \
		kubectl get pods -n $$NS 2>/dev/null || echo "  Namespace not found"; \
		echo ""; \
	done

status-%: ## Show status for a specific namespace (e.g. status-kube-system)
	@echo "=== Namespace: $* ==="
	@kubectl get pods -n $* 2>/dev/null || echo "Namespace $* not found"
	@echo ""
	@kubectl get svc -n $* 2>/dev/null || true
	@echo ""
	@echo "=== Events (last 10) ==="
	@kubectl get events -n $* --sort-by='.lastTimestamp' 2>/dev/null | tail -10 || true

gateway-status: ## Show gateway resources and routing status
	@echo "=== Gateway ==="
	@kubectl get gateway -n $(NS_GATEWAY) 2>/dev/null || echo "No Gateway resources"
	@echo ""
	@echo "=== HTTPRoutes ==="
	@kubectl get httproute -n $(NS_PLATFORM) 2>/dev/null || echo "No HTTPRoute resources"
	@echo ""
	@echo "=== Gateway Status ==="
	@kubectl describe gateway fangorn -n $(NS_GATEWAY) 2>/dev/null | grep -A 20 "Status:" || true

logs: ## Tail all platform pod logs
	kubectl logs -n $(NS_PLATFORM) -l app.kubernetes.io/instance=fangorn -f --tail=50

logs-%: ## Tail specific service logs (e.g. logs-xylem)
	kubectl logs -n $(NS_PLATFORM) -l app.kubernetes.io/component=$* -f --tail=100

logs-keycloak:
	kubectl logs -n $(NS_AUTH) -l $(KEYCLOAK_POD_LABELS) -f --tail=100

watch: ## Continuous pod status
	@while true; do \
			clear; \
			echo "=== Auth ($(NS_AUTH)) ==="; \
			kubectl get pods -n $(NS_AUTH) 2>/dev/null || true; \
			echo ""; \
			echo "=== Platform ($(NS_PLATFORM)) ==="; \
			kubectl get pods -n $(NS_PLATFORM) 2>/dev/null || true; \
			sleep 2; \
	done

port-forward: k8s-check ## Set up port forwarding for infra services
	@bash ./packages/infrastructure/scripts/port-forward.sh start

stop-port-forward: ## Stop all port forwarding
	@bash ./packages/infrastructure/scripts/port-forward.sh stop

restart: k8s-check ## Restart all platform deployments
	@echo "Restarting all platform deployments..."
	kubectl rollout restart -n $(NS_PLATFORM) deployment
	kubectl rollout status -n $(NS_PLATFORM) deployment --timeout=120s
	@$(MAKE) port-forward

restart-%: k8s-check ## Restart a specific deployment (e.g. restart-xylem)
	kubectl rollout restart -n $(NS_PLATFORM) deployment/fangorn-$*
	kubectl rollout status -n $(NS_PLATFORM) deployment/fangorn-$*

# Run only the dbmate migration path of the db-init Job. The normal
# developer flow is `make dev-platform` — a full `helm upgrade` which
# triggers the pre-upgrade hook that runs db-init. But plain pod
# restarts (`kubectl rollout restart`, `make restart-<svc>`) bypass
# hooks, so changes to db/migrations/*.sql land in the repo without
# reaching the cluster. An AWS deploy gets migrations for free (every
# `helm upgrade --install` runs the same hook), so this target is
# local-dev-only.
#
# Mechanism: the Helm `pre-upgrade` hook on db-init-job.yaml fires
# once per upgrade, with `before-hook-creation` cleaning up the prior
# Job, and that Job applies pending migrations with dbmate.
# `--reset-then-reuse-values` renders the chart's current values.yaml
# under the release's own overrides; `--reuse-values` would replay the
# values the release was installed with, so a template reading a key
# added since then fails to render and the hook never runs. The upgrade
# applies the pulled chart, so a pod rolls only where the chart now
# renders it differently.
#
# dbmate records each timestamped migration in `schema_migrations`, so
# already-applied files are skipped. That makes this command the default
# post-pull action for any schema-touching change.
.PHONY: db-migrate
db-migrate: k8s-check ## Apply DB schema migrations (runs the db-init Helm hook in an in-place upgrade)
	@if ! helm status fangorn -n $(NS_PLATFORM) >/dev/null 2>&1; then \
		echo "✗ fangorn Helm release not found in $(NS_PLATFORM) — run 'make dev' first"; \
		exit 1; \
	fi
	@echo "Running DB schema migrations via Helm pre-upgrade hook..."
	@set -a && . ./.env && set +a && \
	helm upgrade fangorn packages/infrastructure/helm/fangorn \
			--namespace $(NS_PLATFORM) \
			--reset-then-reuse-values \
			--timeout 3m \
			--wait
	@echo "✓ DB schema migrations applied"

register-servers: k8s-check
	@./packages/infrastructure/scripts/register-servers.sh

# In-cluster registration Job — the reliable path for an externally managed
# Keycloak: the pod reaches internal Keycloak/Xylem DNS and reads the client
# secret from the k8s secret, neither of which a laptop shell can. The script
# is published as a ConfigMap from its single source, never duplicated.
# Default grant is `password` — it works on the bundled realm (admin/admin) and
# on any existing cluster. Use REGISTER_JOB_GRANT_TYPE=client_credentials for an
# externally managed realm whose fangorn-api service account has the admin role
# — the machine-to-machine flow that needs no admin user. That role is granted
# by the service-account-fangorn-api users[] entry in helm/auth's
# realm-import.yaml; the realm import ignores an existing realm, so an
# already-deployed cluster needs a one-time `kcadm.sh add-roles`.
# The image is Fangorn's build of alpine/kubectl at KUBECTL_VERSION, the one the
# chart consumers use, which adds the bash and jq the script needs. A local k3s
# gets it from `make build-third-party`, which this target runs first, under the
# upstream reference. Any other cluster pulls it from the registry the operator
# images were pushed to, where it is under its ship tag: override
# REGISTER_JOB_IMAGE with that ref, e.g.
# <acct>.dkr.ecr.<region>.<domain>/fangorn-<env>/alpine/kubectl:<ship tag>,
# the tag `make print-ship-tag IMAGE=kubectl` prints.
REGISTER_JOB_IMAGE ?= docker.io/alpine/kubectl:$(KUBECTL_VERSION)
REGISTER_JOB_GRANT_TYPE ?= password
REGISTER_JOB_PULL_SECRETS ?= []

register-servers-job: ## Register MCP servers via an in-cluster Job (works with external Keycloak)
	@if [ "$(IMPORT_TO_K3S)" = "true" ]; then $(MAKE) --no-print-directory build-third-party THIRD_PARTY_IMAGES=kubectl; fi
	@echo "Publishing register-servers.sh as a ConfigMap..."
	@kubectl create configmap fangorn-register-script -n $(NS_PLATFORM) \
		--from-file=register-servers.sh=packages/infrastructure/scripts/register-servers.sh \
		--dry-run=client -o yaml | kubectl apply -f -
	@kubectl delete job fangorn-register-servers -n $(NS_PLATFORM) --ignore-not-found
	@REGISTER_JOB_NAMESPACE=$(NS_PLATFORM) REGISTER_JOB_IMAGE=$(REGISTER_JOB_IMAGE) KEYCLOAK_GRANT_TYPE=$(REGISTER_JOB_GRANT_TYPE) \
		REGISTER_JOB_PULL_SECRETS='$(REGISTER_JOB_PULL_SECRETS)' \
		envsubst '$$REGISTER_JOB_NAMESPACE $$REGISTER_JOB_IMAGE $$KEYCLOAK_GRANT_TYPE $$REGISTER_JOB_PULL_SECRETS' \
		< packages/infrastructure/scripts/register-servers-job.yaml | kubectl apply -f -
	@echo "Waiting for the registration Job to finish..."
	@kubectl logs -f job/fangorn-register-servers -n $(NS_PLATFORM) 2>/dev/null || true
	@kubectl wait --for=condition=complete job/fangorn-register-servers -n $(NS_PLATFORM) --timeout=180s

register-datasets: k8s-check ## Register datasets from DATASETS_FILE into the workspace each entry's workspace_id names
	@./packages/infrastructure/scripts/register-datasets.sh

configure-llm-policy: k8s-check ## Store the platform LLM routing policy and trigger model discovery
	@if [ -f .env ]; then set -a && . ./.env && set +a; fi && \
	./packages/infrastructure/scripts/configure-llm-policy.sh

.PHONY: capability-rollback
capability-rollback: k8s-check ## Roll capability NAME back to version TO, recording REASON (WORKSPACE_ID optional)
	@if [ -f .env ]; then set -a && . ./.env && set +a; fi && \
	NAME="$(NAME)" TO="$(TO)" REASON="$(REASON)" \
	./packages/infrastructure/scripts/capability-rollback.sh

# =============================================================================
# Cleanup
# =============================================================================

.PHONY: mlops-cleanup
mlops-cleanup: k8s-check ## Delete all stale training jobs and predictor endpoints (fixes cluster starvation)
	@echo "Deleting all training Jobs in fangorn-mlops..."
	@kubectl delete jobs --all -n $(NS_MLOPS) --ignore-not-found 2>/dev/null || true
	@echo "Deleting all InferenceServices in fangorn-mlops..."
	@kubectl delete isvc --all -n $(NS_MLOPS) --force --grace-period=0 --ignore-not-found 2>/dev/null || true
	@echo "Deleting orphan Pending pods in fangorn-mlops..."
	@kubectl delete pods --field-selector=status.phase=Pending -n $(NS_MLOPS) --ignore-not-found 2>/dev/null || true
	@echo "✓ MLOps cleanup complete"

.PHONY: clean clean-all
clean: k8s-check ## Remove Helm releases (preserves data volumes)
	@echo "Removing Gateway release..."
	helm uninstall fangorn-gateway -n $(NS_GATEWAY) 2>/dev/null || true
	@echo "Removing Platform release..."
	helm uninstall fangorn -n $(NS_PLATFORM) 2>/dev/null || true
	@echo "Removing Data Services release..."
	helm uninstall fangorn-data -n $(NS_PLATFORM) 2>/dev/null || true
	@echo "Removing Auth release..."
	helm uninstall fangorn-auth -n $(NS_AUTH) 2>/dev/null || true
	@echo "Removing Observability release..."
	helm uninstall fangorn-observability -n $(NS_OBSERVABILITY) 2>/dev/null || true
	@# fangorn-data's Cluster and ValkeyCluster are kept (resource-policy: keep), so
	@# the pods that go are the platform release's.
	@echo "Waiting for resources to terminate..."
	@kubectl wait --for=delete pod -l app.kubernetes.io/instance=fangorn -n $(NS_PLATFORM) --timeout=60s 2>/dev/null || true

clean-all: k8s-check stop-port-forward clean ## Full teardown including PVCs, operators, and gateway
	@./packages/infrastructure/scripts/teardown-local.sh

## section: Utilities (credentials, secrets, codegen)

# =============================================================================
# Utilities
# =============================================================================

.PHONY: setup-env setup-claude setup-codex aws-secret refresh-creds keplr-secret litellm-secret canary unit integ visual shell-% list-images clean-images

setup-env: ## Scaffold .env from .env.template (run this first if you don't have .env yet)
	@if [ -f .env ]; then \
		echo ".env already exists — not overwriting. Edit it directly, or rm .env first."; \
		exit 0; \
	fi
	@if [ ! -f .env.template ]; then \
		echo "ERROR: .env.template missing — repo state is broken"; \
		exit 1; \
	fi
	@cp .env.template .env
	@# Auto-detect EC2 and set a sensible bucket name
	@IMDS_TOKEN=$$(curl -s --connect-timeout 1 -X PUT "http://169.254.169.254/latest/api/token" -H "X-aws-ec2-metadata-token-ttl-seconds: 60" 2>/dev/null || true); \
	if [ -n "$$IMDS_TOKEN" ]; then \
		HOSTNAME=$$(curl -s --connect-timeout 1 -H "X-aws-ec2-metadata-token: $$IMDS_TOKEN" http://169.254.169.254/latest/meta-data/hostname 2>/dev/null | cut -d. -f1 || echo ""); \
		BUCKET_SUFFIX=$${HOSTNAME:-$$(whoami)}; \
		sed -i "s|S3_BUCKET=$(S3_BUCKET_PLACEHOLDER)|S3_BUCKET=fangorn-dev-local-$$BUCKET_SUFFIX|" .env; \
		echo "✓ Created .env from .env.template (EC2 detected)"; \
		echo ""; \
		echo "  Auto-configured:"; \
		echo "    S3_BUCKET = fangorn-dev-local-$$BUCKET_SUFFIX"; \
		echo "    AWS credentials = the EC2 instance role"; \
		echo ""; \
		echo "  Note: AWS_ACCESS_KEY_ID fields are left empty, so 'make dev' gives the"; \
		echo "  pods only the region and each pod fetches the instance role from IMDS"; \
		echo "  itself. That needs a metadata hop limit of 2 or more; see"; \
		echo "  docs/deployment/local-development.md#aws-credentials-on-an-ec2-host"; \
	else \
		echo "✓ Created .env from .env.template"; \
		echo ""; \
		echo "  Next: edit .env and set:"; \
		echo "    S3_BUCKET                — your dev S3 bucket (e.g. fangorn-dev-local-$$USER)"; \
		echo "    AWS_ACCESS_KEY_ID etc.   — run 'make refresh-creds' to pick a profile (or fill .env manually)"; \
	fi
	@echo
	@echo "  Then: 'make dev' to bring up the local cluster."

setup-claude: ## Create Claude Code compat symlinks (CLAUDE.md → AGENTS.md)
	@echo "Creating Claude Code compatibility symlinks..."
	@ln -sfn AGENTS.md CLAUDE.md
	@ln -sfn AGENTS.md docs/CLAUDE.md
	@ln -sfn AGENTS.md packages/infrastructure/CLAUDE.md
	@ln -sfn AGENTS.md packages/tests/integration/CLAUDE.md
	@ln -sfn AGENTS.md src/entmoot/CLAUDE.md
	@ln -sfn AGENTS.md packages/roots/CLAUDE.md
	@ln -sfn AGENTS.md src/roots/CLAUDE.md
	@ln -sfn AGENTS.md src/warden/CLAUDE.md
	@ln -sfn AGENTS.md src/xylem/CLAUDE.md
	@mkdir -p .claude
	@ln -sfn ../.agents/skills .claude/skills
	@cp .agents/mcp/mcp.json .mcp.json
	@echo "✓ Claude Code symlinks ready"

setup-codex: ## Create Codex project config
	@echo "Creating Codex project configuration..."
	@mkdir -p .codex
	@ln -sfn ../.agents/mcp/codex.toml .codex/config.toml
	@echo "✓ Codex config ready"
	@echo "  AGENTS.md and .agents/skills are supported natively."

shell-%: ## Shell into a running pod (e.g. shell-xylem)
	kubectl exec -it -n $(NS_PLATFORM) deploy/fangorn-$* -- /bin/bash

# The namespaces whose pods read the aws-credentials Secret, and the image the
# probe pod uses to check those pods can reach the EC2 instance role.
AWS_CREDENTIALS_NAMESPACES = $(NS_PLATFORM) $(NS_MLOPS) $(NS_INFRASTRUCTURE)
IMDS_PROBE_IMAGE ?= fangorn-python:dev
PUSH_AWS_CREDENTIALS = AWS_CREDENTIALS_NAMESPACES="$(AWS_CREDENTIALS_NAMESPACES)" \
	IMDS_PROBE_IMAGE="$(IMDS_PROBE_IMAGE)" ./packages/infrastructure/scripts/push-aws-credentials.sh

aws-secret: k8s-check ## Push AWS credentials to the cluster, reusing .env/IMDS (non-interactive; used by `make dev`)
	@$(PUSH_AWS_CREDENTIALS) --reuse

refresh-creds: k8s-check ## Rotate AWS credentials (pick a profile/.env/IMDS) and restart all pods
	@# Interactive by default — prompts for the source and validates it is live
	@# before touching the cluster, so a stale .env can never be re-pushed.
	@# Override the prompt non-interactively with `SOURCE=<env|imds|profile>`.
	@$(PUSH_AWS_CREDENTIALS) $(if $(SOURCE),--source $(SOURCE),) --write-env --validate
	@echo "Restarting the deployments that read the credentials..."
	@for NS in $(AWS_CREDENTIALS_NAMESPACES); do \
		kubectl rollout restart deployment -n $$NS -l "app.kubernetes.io/instance=fangorn" 2>/dev/null || true; \
	done
	@echo "✓ Pods restarting with fresh credentials"

keplr-secret: k8s-check ## Create KEPLR credentials secret from .env
	@if [ ! -f .env ]; then echo "Error: .env file not found"; exit 1; fi
	@. ./.env && \
	if [ -z "$${KEPLR_API_KEY}" ]; then echo "Warning: KEPLR_API_KEY not set in .env"; fi && \
	kubectl create secret generic keplr-credentials -n $(NS_PLATFORM) \
			--from-literal=ROOTS_KEPLR_API_KEY="$${KEPLR_API_KEY:-}" \
			--dry-run=client -o yaml | kubectl apply -f -
	@echo "✓ KEPLR credentials secret created/updated"

litellm-secret: k8s-check ## Create the LiteLLM proxy master-key secret for local dev
	@# The in-cluster LiteLLM proxy reads LITELLM_MASTER_KEY from this secret. A
	@# fixed dev value is fine locally — the proxy is only reachable from entmoot
	@# inside the cluster (NetworkPolicy) — but LITELLM_MASTER_KEY in .env overrides it.
	@. ./.env 2>/dev/null; \
	kubectl create secret generic litellm-dev-secret -n $(NS_PLATFORM) \
			--from-literal=master-key="$${LITELLM_MASTER_KEY:-sk-fangorn-dev-litellm-do-not-use-in-production}" \
			--dry-run=client -o yaml | kubectl apply -f -
	@echo "✓ LiteLLM master-key secret created/updated"

## section: Release

# =============================================================================
# Release
# =============================================================================

.PHONY: changelog sbom
changelog: ## Generate CHANGELOG.md from conventional commits between git tags
	@uv run git-cliff --output CHANGELOG.md
	@echo "✓ CHANGELOG.md generated"

# Output is gitignored: the BOMs are derived from the lockfiles, so committing
# them only creates something that can go stale.
# Run `uv sync --all-packages --all-groups` first — license metadata is read from
# the synced .venv, and without it the BOMs are valid but license-less.
sbom: ## Generate CycloneDX SBOMs into sbom/ (add ARGS="--with-dev --images" for more)
	@uv run python -m fangorn_sbom $(ARGS)

## section: ECR (mirror upstream charts to per-env ECR)

# =============================================================================
# ECR Operations
# =============================================================================

mirror-charts: ## Mirror upstream operator charts to ECR
	./packages/infrastructure/scripts/mirror-charts.sh $(ENV_NAME) all

## section: AWS deploy (the 3 commands you usually want)

# -----------------------------------------------------------------------------
# AWS deploy (imperative — same scripts CI uses)
# -----------------------------------------------------------------------------
# Three commands cover every AWS scenario:
#
#   make bootstrap-env TARGET=foo   — brand-new account, end-to-end (scaffold →
#                                     cdk → mirror → push → deploy → register)
#   make deploy-aws    TARGET=foo   — redeploy to an existing env
#   make new-env       TARGET=foo   — scaffold cluster overlay only (rare)
#
# All three honor the same env-var contract (TARGET, AWS_ACCOUNT auto-resolved
# from sts get-caller-identity, AWS_DEFAULT_REGION from the environment or the
# deployment config, with no default — an unset region aborts). CI should use
# the same scripts via deploy-aws.sh — no logic divergence.

.PHONY: bootstrap-env bootstrap-env-check bootstrap-env-dry-run deploy-aws new-env

bootstrap-env: ## Bring up a brand-new AWS env end-to-end (TARGET=<env> [BUNDLE_DIR=<dir> for air-gapped])
	@if [ -z "$(TARGET)" ]; then \
		echo "ERROR: TARGET is required. Example: TARGET=my-region make bootstrap-env"; \
		exit 1; \
	fi
	TARGET=$(TARGET) BUNDLE_DIR=$(BUNDLE_DIR) ./packages/infrastructure/scripts/bootstrap-env.sh

bootstrap-env-check: ## Run preflight checks for an AWS deploy (no changes made)
	@if [ -z "$(TARGET)" ]; then \
		echo "ERROR: TARGET is required. Example: TARGET=integ make bootstrap-env-check"; \
		exit 1; \
	fi
	TARGET=$(TARGET) BUNDLE_DIR=$(BUNDLE_DIR) ./packages/infrastructure/scripts/bootstrap-env.sh --check

bootstrap-env-dry-run: ## Preview what bootstrap-env would do + a real cdk diff (no changes made)
	@if [ -z "$(TARGET)" ]; then \
		echo "ERROR: TARGET is required. Example: TARGET=my-region make bootstrap-env-dry-run"; \
		exit 1; \
	fi
	TARGET=$(TARGET) BUNDLE_DIR=$(BUNDLE_DIR) ./packages/infrastructure/scripts/bootstrap-env.sh --dry-run

bootstrap-env-phase: ## Run ONE bootstrap phase in isolation (TARGET=<env> PHASE=<scaffold|cdk|mirror|push|deploy|register> [FROM=1] [DRY_RUN=1])
	@if [ -z "$(TARGET)" ] || [ -z "$(PHASE)" ]; then \
		echo "ERROR: TARGET and PHASE are required."; \
		echo "  Run just one phase:      TARGET=my-region PHASE=cdk make bootstrap-env-phase"; \
		echo "  Resume from a phase on:  TARGET=my-region PHASE=deploy FROM=1 make bootstrap-env-phase"; \
		echo "  Preview it first:        TARGET=my-region PHASE=cdk DRY_RUN=1 make bootstrap-env-phase"; \
		echo "  Phases: scaffold cdk mirror push deploy register"; \
		exit 1; \
	fi
	TARGET=$(TARGET) ./packages/infrastructure/scripts/bootstrap-env.sh \
		$(if $(FROM),--from,--only) $(PHASE) $(if $(DRY_RUN),--dry-run,)

deploy-aws: ## Redeploy to a TARGET AWS env (re-runs CDK; mirrors only images missing from ECR; no push). Optional PHASE=<phase> [FROM=1]; SKIP_CDK=true to skip CDK. See scripts/deploy-aws.sh.
	@if [ -z "$(TARGET)" ]; then \
		echo "ERROR: TARGET is required. Example: TARGET=integ make deploy-aws"; \
		exit 1; \
	fi
	TARGET=$(TARGET) ./packages/infrastructure/scripts/deploy-aws.sh \
		$(if $(PHASE),$(if $(FROM),--from,--only) $(PHASE),)

deploy-observability: ## Redeploy observability chart to a TARGET AWS env (TARGET=<env>)
	@if [ -z "$(TARGET)" ]; then \
		echo "ERROR: TARGET is required. Example: TARGET=integ make deploy-observability"; \
		exit 1; \
	fi
	TARGET=$(TARGET) MODE=aws ./packages/infrastructure/scripts/helm-deploy-observability.sh

new-env: ## Scaffold clusters/<TARGET>/ only — bootstrap-env does this for you (rare standalone use)
	@if [ -z "$(TARGET)" ]; then \
		echo "ERROR: TARGET is required. Example: TARGET=my-region make new-env"; \
		exit 1; \
	fi
	TARGET=$(TARGET) ./packages/infrastructure/scripts/new-env.sh

## section: Airgap (build installer bundles for offline deployment)

bundle: ## Build air-gap installer bundles (usage: make bundle STAGE=all [ENV_NAME=<env>] [PROFILE=lite|full])
	./packages/infrastructure/scripts/bundle.sh $(or $(STAGE),all) $(if $(ENV_NAME),--env $(ENV_NAME),) \
		$(if $(PROFILE),--profile $(PROFILE),)

bundle-images: ## Build air-gap image bundle (dev + prod)
	./packages/infrastructure/scripts/bundle.sh images

bundle-operators: ## Build air-gap operator bundle (images + charts)
	./packages/infrastructure/scripts/bundle.sh operators

bundle-charts: ## Build air-gap Helm chart bundle ([ENV_NAME=<env>])
	./packages/infrastructure/scripts/bundle.sh charts $(if $(ENV_NAME),--env $(ENV_NAME),)

bundle-dev-infra: ## Build air-gap dev infrastructure bundle (CNPG postgresql, keycloak, valkey operand images)
	./packages/infrastructure/scripts/bundle.sh dev-infra

bundle-dev-env: ## Build air-gap dev environment bundle (dev image + setup script)
	./packages/infrastructure/scripts/bundle.sh dev-env

bundle-source: ## Build the source bundle: repo git bundle + build inputs (docs/deployment/build-from-source.md)
	./packages/infrastructure/scripts/bundle.sh source

rebuild-from-bundle: ## Rebuild a prod image offline on the shipped one (usage: make rebuild-from-bundle IMAGE=python|ui BASE=<image> [DEPS=<image>] TAG=<image> [PUSH=1] [IMPORT_K3S=1])
	./packages/infrastructure/scripts/rebuild-from-bundle.sh \
		$(if $(IMAGE),--image $(IMAGE),) $(if $(BASE),--base $(BASE),) \
		$(if $(DEPS),--deps $(DEPS),) $(if $(TAG),--tag $(TAG),) \
		$(if $(filter-out 0,$(PUSH)),--push,) $(if $(filter-out 0,$(IMPORT_K3S)),--import-k3s,)

## section: Testing

# =============================================================================
# Testing
# =============================================================================

canary: uv-sync ## Run canary tests (quick health check)
	uv run pytest packages/tests/integration/canary/ -v -m canary

# One target per unit suite, so `make -k -j4 unit` reports every failing suite in
# one pass. Without FANGORN_TEST_DATABASE_URL the
# database tests skip; on a host the DuckDB suites need DUCKDB_EXTENSION_DIR
# (docs/deployment/local-development.md).
UNIT_SUITES := unit-heartwood unit-warden unit-xylem unit-entmoot unit-roots \
	unit-roots-geospatial-science unit-infra-scripts unit-helm unit-spark-iceberg \
	unit-eval \
	unit-integration-static unit-architecture unit-sbom \
	unit-ui unit-ui-core unit-ui-react unit-ui-plugins unit-cdk

.PHONY: $(UNIT_SUITES)

unit: $(UNIT_SUITES) ## Run every unit suite (make -k -j4 unit; one suite: make unit-<suite>)

unit-heartwood: uv-sync
	uv run pytest src/heartwood/tests/ -v

unit-warden: uv-sync
	uv run pytest src/warden/tests/ -v

unit-xylem: uv-sync
	uv run pytest src/xylem/tests/ -v

unit-entmoot: uv-sync
	uv run pytest src/entmoot/tests/ -v

unit-roots: uv-sync
	uv run pytest src/roots/tests/ packages/roots/platform/tests/ packages/roots/connectors/tests/ packages/roots/text/tests/ packages/roots/geospatial/tests/ packages/roots/mlops/tests/ -v

unit-roots-geospatial-science: uv-sync
	uv run pytest packages/roots/geospatial/science/tests/ -v

unit-infra-scripts: uv-sync
	uv run pytest packages/infrastructure/scripts/tests/ -v

unit-helm: uv-sync
	uv run --package spark-iceberg --group dev pytest packages/infrastructure/helm/tests/ -v

unit-spark-iceberg: uv-sync
	uv run --package spark-iceberg --group dev pytest packages/services/spark-iceberg/tests/ -v

unit-eval: uv-sync
	uv run pytest packages/tests/eval/harness/tests/ packages/tests/eval/harness/auditor/tests/ -v

unit-integration-static: uv-sync
	uv run pytest packages/tests/integration/ -v -m static

unit-architecture: uv-sync
	uv run pytest packages/tests/architecture/ -v

unit-sbom: uv-sync
	uv run pytest packages/sbom-generator/tests/ -v

unit-ui:
	npm run test --workspace=packages/ui/app -- --coverage

unit-ui-core:
	npm run test --workspace=packages/ui/core -- --coverage

unit-ui-react:
	npm run test --workspace=packages/ui/react -- --coverage

unit-ui-plugins:
	npm run test --workspace=packages/ui/plugins -- --coverage

unit-cdk:
	NODE_OPTIONS=--max-old-space-size=4096 npm test --workspace=packages/infrastructure/aws -- --coverage

integ: canary ## Run integration tests (e2e + integration)
	@echo "Running integration tests (e2e + integration package)..."
	@echo "Note: Ensure port-forward is running (make port-forward)"
	cd packages/ui/app && K8S_INTEGRATION=1 npx playwright test --grep-invert "@visual"
	uv run pytest packages/tests/integration/ -v -m "not nightly"

eval: ## Run eval harness as k8s job (usage: make eval TARGET=<env> DATASET=benchmark MODEL=opus-4.5 MODE=chat)
	AWS_REGION=us-east-1 ./packages/tests/eval/harness/job/run-eval.sh $(DATASET) $(MODEL) $(MODE)

eval-build: ## Build + push eval image, then run (usage: make eval-build TARGET=<env> DATASET=benchmark MODEL=opus-4.5 MODE=chat)
	AWS_REGION=us-east-1 ./packages/tests/eval/harness/job/run-eval.sh $(DATASET) $(MODEL) $(MODE) --build

visual: ## Run visual regression tests
	@echo "Running visual regression tests (screenshot comparison)..."
	cd packages/ui/app && K8S_INTEGRATION=1 npx playwright test --grep "@visual"

fuzz: ## Run UI fuzz tests (use FUZZ_SEED=<n> to reproduce, FUZZ_ACTIONS=<n> to control intensity)
	@echo "Reports will be written to packages/ui/app/test-results/fuzz/"
	cd packages/ui/app && npx playwright test --project=fuzz

## section: k3s utilities (image import, etc.)

# =============================================================================
# k3s Utilities
# =============================================================================

list-images: ## List fangorn images in k3s containerd
	@sudo /usr/local/bin/k3s ctr images ls | grep -E "(fangorn|REPOSITORY)" || echo "No fangorn images found"

clean-images: ## Remove fangorn images from k3s
	@sudo /usr/local/bin/k3s ctr images ls | grep fangorn | awk '{print $$1}' | xargs -r sudo /usr/local/bin/k3s ctr images rm
	@echo "✓ Fangorn images removed from k3s"
