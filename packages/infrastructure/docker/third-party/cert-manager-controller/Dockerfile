# The cert-manager controller rebuilt from the same release by a current Go,
# with the modules the scan flags raised to their fixed versions (see
# raise-go-deps.sh). The controller is a Go module of its own.
ARG BASE_IMAGE
FROM public.ecr.aws/docker/library/golang:1.27.4 AS build
ARG BASE_IMAGE
ENV GOTOOLCHAIN=local
ENV CGO_ENABLED=0
COPY packages/infrastructure/docker/raise-go-deps.sh /usr/local/bin/raise-go-deps
# The image is tagged with the release it is built from.
RUN git clone --quiet --depth 1 --branch "${BASE_IMAGE##*:}" \
      https://github.com/cert-manager/cert-manager /src
WORKDIR /src/cmd/controller
RUN raise-go-deps github.com/go-jose/go-jose/v4@v4.1.6 golang.org/x/net@v0.62.0 \
 && go build -trimpath -o /out/controller -ldflags "-w -s \
      -X github.com/cert-manager/cert-manager/pkg/util.AppVersion=${BASE_IMAGE##*:} \
      -X github.com/cert-manager/cert-manager/pkg/util.AppGitCommit=$(git rev-parse HEAD)" \
      main.go

FROM ${BASE_IMAGE}
# A bump (operator-versions.env) changes the ship tag, so the rebuild re-pulls
# BASE_IMAGE and picks up its latest patches.
ARG SECURITY_PATCH_EPOCH=local
COPY --from=build /out/controller /app/cmd/controller/controller
