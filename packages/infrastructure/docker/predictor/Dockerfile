# Lightweight predictor image for ml.deploy(code=...) compute endpoints, with
# or without a bound model.
#
# ~500MB vs ~3GB for fangorn-python: only the scientific Python stack predictor
# functions need (numpy, scipy, pandas, sklearn, h3) plus the kserve model
# server framework. The harness loads source from STORAGE_URI (downloaded by
# KServe's storage initializer), wraps it in kserve.Model, and serves the KServe
# v1 predict API on 8080.
#
# Which deploy shapes land here — and which run on KServe's built-in framework
# runtimes instead — is documented once, in the harness module docstring
# (packages/roots/mlops/fangorn/roots/mlops/predictor/harness.py). Model-backed
# compute is the shape that makes the version pins below load-bearing.

# uv comes from the PyPI release the root `uv==` pin names, so Renovate moves
# both on one release-age clock (uv-toolchain group).
# renovate: datasource=pypi depName=uv versioning=pep440
ARG UV_VERSION=0.13.10
FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

# The Python MINOR version must match the training image (fangorn-python, built
# on python:3.13 from the workspace's requires-python >=3.13). Not a style
# preference: mlflow logs sklearn models with cloudpickle, which serialises any
# class defined in the training script BY VALUE — as raw code objects, whose
# bytecode format is CPython-minor-version specific. Unpickling a 3.13 code
# object under 3.12 does not raise; it builds a malformed object that SEGFAULTS
# the moment the method is called, i.e. on the first request to an otherwise
# healthy-looking endpoint. Standard estimators (StandardScaler,
# LogisticRegression) survive the gap because they pickle by reference, which is
# why this stayed hidden until feature engineering moved inside the model.
FROM public.ecr.aws/docker/library/python:3.13-slim AS prod

ENV PYTHONUNBUFFERED=1

ARG SECURITY_PATCH_EPOCH=local
RUN apt-get update && apt-get upgrade -y && \
    apt-get install -y --no-install-recommends libgomp1 && \
    rm -rf /var/lib/apt/lists/*

# Install uv for fast, prebuilt wheel resolution
COPY --from=uv /uv /usr/local/bin/uv

# Non-root user (created early so COPY --chown works)
RUN useradd -m -u 1000 predictor

WORKDIR /app

# Install Python deps (uv pulls manylinux prebuilt wheels — no compilers needed)
COPY packages/infrastructure/docker/predictor/requirements.txt \
     packages/infrastructure/docker/predictor/overrides.txt ./
RUN uv pip install --system --no-cache --override overrides.txt -r requirements.txt

# Install fangorn-roots-geospatial-science from source (local workspace package, not on PyPI).
#
# Constrained by requirements.txt: resolving the science library's own
# dependency floors here is free to *add* packages but must not move a version this image
# deliberately pinned. Unconstrained, this step silently upgraded numpy past the
# pyarrow/pandas wheels installed above and shipped an image that could not
# import pandas at all. A future floor bump in fangorn-roots-geospatial-science
# now fails the build here instead.
COPY packages/roots/geospatial/science/ /tmp/roots-geospatial-science/
# kics-scan ignore-line
RUN uv pip install --system --no-cache \
        -c requirements.txt --override overrides.txt /tmp/roots-geospatial-science && \
    rm -rf /tmp/roots-geospatial-science

# uv installs the packages, so the base image's pip is never used.
RUN python -m pip uninstall --yes pip

# kics-scan ignore-line
COPY --chown=predictor:predictor packages/roots/mlops/fangorn/roots/mlops/predictor/ /app/predictor/

USER predictor

EXPOSE 8080

ENTRYPOINT ["python", "-m", "predictor"]
