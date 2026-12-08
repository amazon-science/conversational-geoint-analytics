# The KServe controller rebuilt from the same release by a current Go, with the
# modules the scan flags raised to their fixed versions (see raise-go-deps.sh).
# KServe holds gRPC and go-jose at patched versions with replace directives;
# those are dropped so the raised requirements apply. KEDA's fix raises modules
# whose new requirements go.sum doesn't list yet, so the build may record their
# checksums (-mod=mod).
ARG BASE_IMAGE
FROM public.ecr.aws/docker/library/golang:1.27.4 AS build
ARG BASE_IMAGE
ENV GOTOOLCHAIN=local
ENV CGO_ENABLED=0
COPY packages/infrastructure/docker/raise-go-deps.sh /usr/local/bin/raise-go-deps
# The image is tagged with the release it is built from.
RUN git clone --quiet --depth 1 --branch "${BASE_IMAGE##*:}" \
      https://github.com/kserve/kserve /src
WORKDIR /src
RUN go mod edit -dropreplace google.golang.org/grpc \
      -dropreplace github.com/go-jose/go-jose/v4 \
 && raise-go-deps github.com/go-jose/go-jose/v4@v4.1.6 \
      github.com/kedacore/keda/v2@v2.21.0 golang.org/x/crypto@v0.55.0 \
      golang.org/x/net@v0.62.0 golang.org/x/text@v0.41.0 \
      google.golang.org/grpc@v1.83.2 \
 && go build -mod=mod -a -o /out/manager ./cmd/manager

FROM ${BASE_IMAGE}
# A bump (operator-versions.env) changes the ship tag, so the rebuild re-pulls
# BASE_IMAGE and picks up its latest patches.
ARG SECURITY_PATCH_EPOCH=local
COPY --from=build /out/manager /manager
