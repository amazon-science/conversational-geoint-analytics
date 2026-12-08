# alpine/kubectl with the bash and jq the in-cluster scripts need
# (register-servers.sh), in place of alpine/k8s and its dozen extra tools. Its
# kubectl is rebuilt from the same release by a current Go, with the modules
# the scan flags raised to their fixed versions (see raise-go-deps.sh).
ARG BASE_IMAGE
FROM public.ecr.aws/docker/library/golang:1.27.4 AS build
ARG BASE_IMAGE
ENV GOTOOLCHAIN=local
ENV CGO_ENABLED=0
COPY packages/infrastructure/docker/raise-go-deps.sh /usr/local/bin/raise-go-deps
# The image is tagged with the release it is built from, less the git tag's v.
RUN git clone --quiet --depth 1 --branch "v${BASE_IMAGE##*:}" \
      https://github.com/kubernetes/kubernetes /src
WORKDIR /src
RUN raise-go-deps golang.org/x/net@v0.62.0 golang.org/x/text@v0.41.0 \
 && make WHAT=cmd/kubectl \
 && install -D _output/bin/kubectl /out/kubectl

FROM ${BASE_IMAGE}
ARG SECURITY_PATCH_EPOCH=local
RUN apk upgrade --no-cache && apk add --no-cache bash jq
COPY --from=build /out/kubectl /usr/local/bin/kubectl
