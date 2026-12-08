# The official postgres image with gosu rebuilt by a current Go. gosu's release
# binaries stay on the Go they were first built with, and scanners flag that
# Go's standard library.
ARG BASE_IMAGE
FROM public.ecr.aws/docker/library/golang:1.27.4-alpine AS gosu
# renovate: datasource=github-tags depName=tianon/gosu versioning=loose
ARG GOSU_VERSION=1.20
RUN apk add --no-cache git \
 && git clone --depth 1 --branch "${GOSU_VERSION}" https://github.com/tianon/gosu.git /src
WORKDIR /src
RUN CGO_ENABLED=0 go build -trimpath -ldflags '-d -s -w' -o /gosu . \
 && /gosu --version

FROM ${BASE_IMAGE}
# A bump (operator-versions.env) changes the ship tag, so the rebuild re-pulls
# BASE_IMAGE and picks up its latest patches.
ARG SECURITY_PATCH_EPOCH=local
COPY --from=gosu /gosu /usr/local/bin/gosu
RUN gosu nobody true
