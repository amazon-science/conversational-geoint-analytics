# Ollama with its Ubuntu packages patched.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG SECURITY_PATCH_EPOCH=local
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
