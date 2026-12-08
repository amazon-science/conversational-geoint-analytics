# kube-rbac-proxy rebuilt from the same release, with the modules the scan flags
# raised to their fixed versions (see raise-go-deps.sh).
ARG BASE_IMAGE
FROM public.ecr.aws/docker/library/golang:1.27.4 AS build
ARG BASE_IMAGE
ENV GOTOOLCHAIN=local
ENV CGO_ENABLED=0
COPY packages/infrastructure/docker/raise-go-deps.sh /usr/local/bin/raise-go-deps
# The image is tagged with the release it is built from.
RUN git clone --quiet --depth 1 --branch "${BASE_IMAGE##*:}" \
      https://github.com/brancz/kube-rbac-proxy /src
WORKDIR /src
RUN raise-go-deps golang.org/x/net@v0.62.0 \
 && go build -o /out/kube-rbac-proxy -ldflags "-w -s \
      -X k8s.io/component-base/version.gitVersion=${BASE_IMAGE##*:} \
      -X k8s.io/component-base/version.gitCommit=$(git rev-parse HEAD) \
      -X k8s.io/component-base/version/verflag.programName=kube-rbac-proxy" \
      ./cmd/kube-rbac-proxy

FROM ${BASE_IMAGE}
# A bump (operator-versions.env) changes the ship tag, so the rebuild re-pulls
# BASE_IMAGE and picks up its latest patches.
ARG SECURITY_PATCH_EPOCH=local
COPY --from=build /out/kube-rbac-proxy /usr/local/bin/kube-rbac-proxy
