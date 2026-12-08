# dbmate with its Alpine packages patched and its binary rebuilt from the same
# release by a current Go, with the modules the scan flags raised to their fixed
# versions (see raise-go-deps.sh). Its Makefile links SQLite in statically with
# cgo, as the release build does.
ARG BASE_IMAGE
FROM public.ecr.aws/docker/library/golang:1.27.4 AS build
ARG BASE_IMAGE
ENV GOTOOLCHAIN=local
COPY packages/infrastructure/docker/raise-go-deps.sh /usr/local/bin/raise-go-deps
# The image is tagged with the release it is built from, less the git tag's v.
RUN git clone --quiet --depth 1 --branch "v${BASE_IMAGE##*:}" \
      https://github.com/amacneil/dbmate /src
WORKDIR /src
RUN raise-go-deps github.com/klauspost/compress@v1.18.7 golang.org/x/net@v0.62.0 \
 && make build

FROM ${BASE_IMAGE}
ARG SECURITY_PATCH_EPOCH=local
RUN apk upgrade --no-cache
COPY --from=build /src/dist/dbmate /usr/local/bin/dbmate
