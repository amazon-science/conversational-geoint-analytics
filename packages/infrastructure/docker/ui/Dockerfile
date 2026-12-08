# Multi-stage Dockerfile for Fangorn UI (Next.js)
# Targets:
#   - dev: Next.js dev server with hot reload (node_modules baked in for init container copy)
#   - prod: Standalone Next.js server
#
# In CI, BASE_IMAGE points to a pre-built fangorn-ui-base image containing
# Node.js + all npm dependencies. This avoids Kaniko re-extracting node_modules
# on every source change.
#
# Locally, build the base first:
#   make build-ui-base
#   make build-ui-dev
#
# Stage order matters: Kaniko builds stages sequentially by index regardless
# of --target, so prod-only stages (builder, prod) come before dev to avoid
# wasting time building dev when --target=prod is used in CI.

# =============================================================================
# Deps stage — pulls from pre-built deps image
# =============================================================================
ARG BASE_IMAGE=fangorn-ui-base:local
# Package sources; build-sources.local.env overrides them (build-from-source.md).
ARG NODE_IMAGE=public.ecr.aws/docker/library/node
FROM ${BASE_IMAGE} AS deps

# =============================================================================
# Runtime base — minimal Node.js for dev/prod stages (no node_modules)
# =============================================================================
# checkov:skip=CKV_DOCKER_7:USER is set in the final prod/dev stages (not intermediate build stages)
FROM ${NODE_IMAGE}:24-alpine AS runtime-base

# Bust Kaniko layer cache for security patches (same ARG as base image).
ARG SECURITY_PATCH_EPOCH=local
ARG APK_MIRROR=
ARG NPM_REGISTRY=
COPY packages/infrastructure/docker/ca/ /tmp/build-ca/
COPY packages/infrastructure/docker/build-sources.sh /usr/local/bin/build-sources.sh
# npm has one source of truth: packageManager in the root package.json.
COPY package.json /tmp/package.json
# One layer, so the mirror config is gone before the prod image is built on it.
# alpine-baselayout 3.7.2 breaks in Kaniko (tries to rm read-only /var/run/secrets)
RUN build-sources.sh \
    && apk update && apk upgrade --no-cache --ignore alpine-baselayout --ignore alpine-baselayout-data \
    && npm install -g "$(node -p 'require("/tmp/package.json").packageManager')" \
    && test "npm@$(npm --version)" = \
       "$(node -p 'require("/tmp/package.json").packageManager')" \
    && rm -rf /tmp/build-ca /usr/local/bin/build-sources.sh /usr/local/etc/npmrc \
       /tmp/package.json

# =============================================================================
# Builder stage — production build
# =============================================================================
FROM runtime-base AS builder
WORKDIR /app

# node_modules is the expensive, cache-worthy artifact — take it from the base.
# The workspace SDK packages, however, are FIRST-PARTY SOURCE and must come from
# the build context, not the base image: the base is only rebuilt on lockfile
# changes, so pulling SDK source --from=deps would compile the app against a
# stale snapshot (e.g. a new @fangorn/core export would appear "not found").
COPY --from=deps /app/node_modules ./node_modules
COPY packages/ui/core ./packages/ui/core
COPY packages/ui/react ./packages/ui/react
COPY packages/ui/plugins ./packages/ui/plugins
COPY packages/ui/app/ .

ENV NEXT_TELEMETRY_DISABLED=1
ENV NODE_OPTIONS="--experimental-vm-modules --no-warnings"

# Production build (Turbopack, the Next 16 default — same bundler as `next dev`).
# kics-scan ignore-line
# `--no-lint` was removed: Next 16 dropped the flag, so the old
# `npm run build -- --no-lint || npm run build` errored on the first arm and the
# fallback ran; lint is its own CI job and next.config sets
# `typescript.ignoreBuildErrors`. (The `ENOENT .node_modules-<hash>` this job
# used to hit was a stray npm staging symlink under packages/ui/app that had
# kics-scan ignore-line
# been committed by accident and copied into the build context — now removed and
# ignored via .gitignore + .dockerignore, so Next's build scan no longer stats a
# dangling target.)
RUN npm run build

# =============================================================================
# Production target — standalone Next.js server
# kics-scan ignore-line
# =============================================================================
FROM runtime-base AS prod
WORKDIR /app

ENV NODE_ENV=production

# kics-scan ignore-line
RUN addgroup --system --gid 1001 nodejs && \
    adduser --system --uid 1001 nextjs

# Copy public assets
COPY --from=builder --chown=nextjs:nodejs /app/public ./public

# kics-scan ignore-line

# Copy startup script
COPY --from=builder --chown=nextjs:nodejs /app/scripts ./scripts

# Standalone output + static assets
# kics-scan ignore-line
# https://nextjs.org/docs/advanced-features/output-file-tracing
# kics-scan ignore-line
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
# kics-scan ignore-line
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static

RUN chmod +x ./scripts/start.cjs

USER nextjs

EXPOSE 3000

# kics-scan ignore-line
ENV PORT=3000
ENV HOSTNAME="0.0.0.0"

HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD node -e "require('http').get('http://localhost:3000/', (res) => { process.exit(res.statusCode === 200 ? 0 : 1); }).on('error', () => { process.exit(1); });"

# What a source-only rebuild on this image can't change (scripts/rebuild-stamp.sh).
ARG REBUILD_STAMP=
LABEL fangorn.rebuild-stamp="${REBUILD_STAMP}"

CMD ["node", "./scripts/start.cjs"]

# kics-scan ignore-line

# kics-scan ignore-line
# =============================================================================
# kics-scan ignore-line
# Development target — Next.js dev server with hot reload
# In k8s: source mounted via hostPath, node_modules via init container copy
# (Last stage: Kaniko skips this entirely when --target=prod is used in CI)
# =============================================================================
# kics-scan ignore-line
FROM runtime-base AS dev
WORKDIR /app

RUN addgroup --system --gid 1001 nodejs && \
    adduser --system --uid 1001 nextjs && \
    chown nextjs:nodejs /app

COPY --from=deps --chown=nextjs:nodejs /app/node_modules ./node_modules
# The manifests node_modules was installed from, which Dockerfile.overlay checks
# a checkout against before it builds the prod image on this node_modules.
COPY --from=deps /app/package.json /app/package-lock.json /opt/ui-deps/
# kics-scan ignore-line
COPY --from=deps --chown=nextjs:nodejs /app/packages/ui/core ./packages/ui/core
# kics-scan ignore-line
COPY --from=deps --chown=nextjs:nodejs /app/packages/ui/react ./packages/ui/react
# kics-scan ignore-line
COPY --from=deps --chown=nextjs:nodejs /app/packages/ui/plugins ./packages/ui/plugins
# kics-scan ignore-line
COPY --chown=nextjs:nodejs packages/ui/app/ .

USER nextjs

EXPOSE 3000

ENV NODE_ENV=development
# The same stamp as the prod image, so a rebuild can tell the two came from one
# release (scripts/rebuild-stamp.sh).
ARG REBUILD_STAMP=
LABEL fangorn.rebuild-stamp="${REBUILD_STAMP}"
ENV NEXT_TELEMETRY_DISABLED=1

# /app/public is a hostPath mount at runtime, so the public/ assets are staged
# when the container starts (`stage-assets`, the same step as predev/prebuild);
# npx keeps next as PID 1.
CMD ["sh", "-c", "npm run stage-assets && exec npx next dev --hostname 0.0.0.0 --port 3000"]
