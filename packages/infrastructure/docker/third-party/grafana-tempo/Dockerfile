# Tempo rebuilt from the same release by a current Go, with the modules the scan
# flags raised to their fixed versions (see raise-go-deps.sh, which also
# refreshes Tempo's vendor directory).
ARG BASE_IMAGE
FROM public.ecr.aws/docker/library/golang:1.27.4 AS build
ARG BASE_IMAGE
ENV GOTOOLCHAIN=local
ENV CGO_ENABLED=0
COPY packages/infrastructure/docker/raise-go-deps.sh /usr/local/bin/raise-go-deps
# The image is tagged with the release it is built from, less the git tag's v.
RUN git clone --quiet --depth 1 --branch "v${BASE_IMAGE##*:}" \
      https://github.com/grafana/tempo /src
WORKDIR /src
RUN raise-go-deps github.com/go-jose/go-jose/v4@v4.1.6 golang.org/x/net@v0.62.0 \
 && GOAMD64=v2 go build -mod vendor -o /out/tempo -ldflags "-w \
      -X main.Branch=HEAD -X main.Revision=$(git rev-parse --short HEAD) \
      -X main.Version=v${BASE_IMAGE##*:}" \
      ./cmd/tempo

FROM ${BASE_IMAGE}
# A bump (operator-versions.env) changes the ship tag, so the rebuild re-pulls
# BASE_IMAGE and picks up its latest patches.
ARG SECURITY_PATCH_EPOCH=local
COPY --from=build /out/tempo /tempo
