# KServe's sklearn server with its Debian packages patched and the Python
# packages that carry CVEs upgraded inside its environment.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
USER root
ARG SECURITY_PATCH_EPOCH=local
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
RUN pip --python /prod_venv/bin/python install --no-cache-dir --upgrade \
      aiohttp anyio black certifi filelock fsspec oauthlib pillow pyasn1 pyjwt urllib3 \
 && pip --python /prod_venv/bin/python check \
 && pip uninstall --yes setuptools wheel pip
USER 1000
