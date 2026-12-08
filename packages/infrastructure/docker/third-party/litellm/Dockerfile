# LiteLLM with its Wolfi packages patched and the Python packages that carry
# CVEs, and that LiteLLM's own pins let move, upgraded inside its environment.
#
# Upstream also installs its admin MCP connector (litellm-admin-mcp) into
# /app/.venv, where it pins an mcp that LiteLLM's own mcp requirement excludes,
# so `uv pip check` fails. Nothing in that venv declares a dependency on it, and
# LiteLLM imports it lazily only when LITELLM_ENABLE_ADMIN_MCP is set, which we
# never do; the connector's own venv in /opt/liteadmin is untouched. So it is
# uninstalled (a no-op once upstream drops it) before a strict `uv pip check`.
ARG BASE_IMAGE
# renovate: datasource=pypi depName=uv versioning=pep440
ARG UV_VERSION=0.13.10
FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

FROM ${BASE_IMAGE}
ARG SECURITY_PATCH_EPOCH=local
# From v1.111.0 upstream runs as nonroot (65532), which cannot lock the apk
# database; patch as root and restore upstream's user at the end.
USER root
RUN apk upgrade --no-cache
COPY --from=uv /uv /tmp/uv
RUN /tmp/uv pip install --python /app/.venv/bin/python --no-cache --upgrade \
      dnspython oauthlib pyasn1 pypdf \
 && /tmp/uv pip uninstall --python /app/.venv/bin/python litellm-admin-mcp \
 && /tmp/uv pip check --python /app/.venv/bin/python \
 && rm /tmp/uv
USER 65532:65532
