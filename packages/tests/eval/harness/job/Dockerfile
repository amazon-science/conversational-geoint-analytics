# Eval harness image — extends the platform Python image with eval code.
# Build: docker build -t fangorn-eval:latest --build-arg BASE_IMAGE=<ecr>/fangorn-python:latest -f packages/tests/eval/harness/job/Dockerfile .

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# Copy eval harness and datasets
COPY packages/tests/eval /app/packages/tests/eval
# Component catalog: diagnostics use it to tell a disabled real server from a
# tool name the agent invented (diagnostics.platform_servers).
COPY packages/infrastructure/config/components.yaml /app/packages/infrastructure/config/components.yaml

# Install eval-specific deps (pyyaml for dataset loading)
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install pyyaml python-dotenv --system 2>/dev/null || true

WORKDIR /app

# Default entrypoint runs the eval harness
ENTRYPOINT ["python", "-m", "packages.tests.eval.harness"]
