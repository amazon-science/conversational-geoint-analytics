# metrics-server rebuilt from the same release, with the modules the scan flags
# raised to their fixed versions (see raise-go-deps.sh).
#
# Build with the Go minor the release's go.mod declares, not a newer one. Built
# by Go 1.27, v0.9.1 serves a malformed OpenAPI v2 (kube-openapi's `inline`
# fields come out as literal keys), the API server cannot turn the aggregated
# spec into protobuf, and every client-validated `kubectl create` of a List
# fails with "the server is currently unable to handle the request". The guard
# below fails the build when a new release moves to another Go minor, so this
# pin is raised deliberately rather than drifting.
ARG BASE_IMAGE
FROM public.ecr.aws/docker/library/golang:1.26.11 AS build
ARG BASE_IMAGE
ENV GOTOOLCHAIN=local
ENV CGO_ENABLED=0
COPY packages/infrastructure/docker/raise-go-deps.sh /usr/local/bin/raise-go-deps
# The image is tagged with the release it is built from.
RUN git clone --quiet --depth 1 --branch "${BASE_IMAGE##*:}" \
      https://github.com/kubernetes-sigs/metrics-server /src
WORKDIR /src
RUN want=$(go mod edit -json | sed -n 's/^\t"Go": "\([0-9]*\.[0-9]*\).*/\1/p') \
 && have=$(go env GOVERSION | sed 's/^go\([0-9]*\.[0-9]*\).*/\1/') \
 && if [ "$want" != "$have" ]; then \
      echo "metrics-server ${BASE_IMAGE##*:} declares Go $want; this stage is Go $have." \
           "Move the golang image to the latest $want patch." >&2; exit 1; \
    fi
RUN raise-go-deps golang.org/x/crypto@v0.55.0 golang.org/x/net@v0.62.0 \
      golang.org/x/text@v0.41.0 google.golang.org/grpc@v1.83.2 \
 && make metrics-server GIT_TAG="${BASE_IMAGE##*:}"

FROM ${BASE_IMAGE}
# A bump (operator-versions.env) changes the ship tag, so the rebuild re-pulls
# BASE_IMAGE and picks up its latest patches.
ARG SECURITY_PATCH_EPOCH=local
COPY --from=build /src/metrics-server /metrics-server
