# The Spark operator controller with its Ubuntu packages patched, its binary
# rebuilt from the same release by a current Go, and its Spark distribution cut
# down to what spark-submit needs to create a driver pod.
#
# - raise-go-deps.sh raises the Go modules the scan flags to their fixed
#   versions.
# - prune-jars.py removes the jars pruned-jars.txt lists, and the kernel headers
#   package, which carries most of the base image's CVEs, goes too. The base
#   image has no Python, so the script runs in a stage of its own on a copy of
#   the distribution's jars.
# - replace-jars.sh swaps the distribution's Netty, Snappy, LZ4, ZooKeeper,
#   Jackson and Guava jars for newer releases, as the Spark image does.
ARG BASE_IMAGE
# renovate: datasource=maven depName=io.netty:netty-handler registryUrl=https://repo1.maven.org/maven2
ARG NETTY_VERSION=4.2.19.Final
# renovate: datasource=maven depName=org.xerial.snappy:snappy-java registryUrl=https://repo1.maven.org/maven2
ARG SNAPPY_VERSION=1.1.10.12
# renovate: datasource=maven depName=org.apache.zookeeper:zookeeper registryUrl=https://repo1.maven.org/maven2
ARG ZOOKEEPER_VERSION=3.9.7
# lz4-java's fixes ship in the at.yawk.lz4 fork (org.lz4:lz4-java 1.8.1 is a
# relocation to it), which keeps every net.jpountz class of 1.8.0.
# renovate: datasource=maven depName=at.yawk.lz4:lz4-java registryUrl=https://repo1.maven.org/maven2
ARG LZ4_VERSION=1.12.1
# Every Jackson module moves together: jackson-module-scala accepts only a
# databind of its own minor. jackson-annotations has had no patch releases
# since 2.20, so the distribution's copy stays.
# renovate: datasource=maven depName=com.fasterxml.jackson.core:jackson-databind registryUrl=https://repo1.maven.org/maven2
ARG JACKSON_VERSION=2.21.8
# renovate: datasource=maven depName=com.google.guava:guava registryUrl=https://repo1.maven.org/maven2
ARG GUAVA_VERSION=33.7.2-jre
# The failureaccess release GUAVA_VERSION's POM requires.
ARG FAILUREACCESS_VERSION=1.0.3

FROM public.ecr.aws/docker/library/golang:1.27.4 AS operator
ARG BASE_IMAGE
ENV GOTOOLCHAIN=local
COPY packages/infrastructure/docker/raise-go-deps.sh /usr/local/bin/raise-go-deps
# The controller image is tagged with the release it is built from.
RUN git clone --quiet --depth 1 --branch "v${BASE_IMAGE##*:}" \
      https://github.com/kubeflow/spark-operator.git /src
WORKDIR /src
RUN raise-go-deps go.opentelemetry.io/otel@v1.41.0 golang.org/x/mod@v0.40.0 \
      golang.org/x/net@v0.62.0 golang.org/x/text@v0.41.0 \
 && make build-operator

# kics-scan ignore-line
FROM public.ecr.aws/docker/library/alpine:3.25 AS jars
ARG NETTY_VERSION
ARG SNAPPY_VERSION
ARG ZOOKEEPER_VERSION
ARG LZ4_VERSION
ARG JACKSON_VERSION
ARG GUAVA_VERSION
ARG FAILUREACCESS_VERSION
ARG MAVEN_REPOSITORY=https://maven-central.storage-download.googleapis.com/maven2
ARG MAVEN_RETRIES=6
RUN apk add --no-cache curl
COPY packages/infrastructure/docker/maven-jars.sh /usr/local/bin/maven-jars.sh
RUN sh /usr/local/bin/maven-jars.sh /spark-jar-updates \
    "io.netty:netty-all:${NETTY_VERSION}" \
    "io.netty:netty-buffer:${NETTY_VERSION}" \
    "io.netty:netty-codec:${NETTY_VERSION}" \
    "io.netty:netty-codec-base:${NETTY_VERSION}" \
    "io.netty:netty-codec-compression:${NETTY_VERSION}" \
    "io.netty:netty-codec-dns:${NETTY_VERSION}" \
    "io.netty:netty-codec-http:${NETTY_VERSION}" \
    "io.netty:netty-codec-http2:${NETTY_VERSION}" \
    "io.netty:netty-codec-socks:${NETTY_VERSION}" \
    "io.netty:netty-common:${NETTY_VERSION}" \
    "io.netty:netty-handler:${NETTY_VERSION}" \
    "io.netty:netty-handler-proxy:${NETTY_VERSION}" \
    "io.netty:netty-resolver:${NETTY_VERSION}" \
    "io.netty:netty-resolver-dns:${NETTY_VERSION}" \
    "io.netty:netty-transport:${NETTY_VERSION}" \
    "io.netty:netty-transport-classes-epoll:${NETTY_VERSION}" \
    "io.netty:netty-transport-classes-kqueue:${NETTY_VERSION}" \
    "io.netty:netty-transport-native-epoll:${NETTY_VERSION}:linux-aarch_64" \
    "io.netty:netty-transport-native-epoll:${NETTY_VERSION}:linux-riscv64" \
    "io.netty:netty-transport-native-epoll:${NETTY_VERSION}:linux-x86_64" \
    "io.netty:netty-transport-native-kqueue:${NETTY_VERSION}:osx-aarch_64" \
    "io.netty:netty-transport-native-kqueue:${NETTY_VERSION}:osx-x86_64" \
    "io.netty:netty-transport-native-unix-common:${NETTY_VERSION}" \
    "org.xerial.snappy:snappy-java:${SNAPPY_VERSION}" \
    "org.apache.zookeeper:zookeeper:${ZOOKEEPER_VERSION}" \
    "org.apache.zookeeper:zookeeper-jute:${ZOOKEEPER_VERSION}" \
    "at.yawk.lz4:lz4-java:${LZ4_VERSION}" \
    "com.fasterxml.jackson.core:jackson-core:${JACKSON_VERSION}" \
    "com.fasterxml.jackson.core:jackson-databind:${JACKSON_VERSION}" \
    "com.fasterxml.jackson.dataformat:jackson-dataformat-yaml:${JACKSON_VERSION}" \
    "com.fasterxml.jackson.datatype:jackson-datatype-jsr310:${JACKSON_VERSION}" \
    "com.fasterxml.jackson.module:jackson-module-scala_2.13:${JACKSON_VERSION}" \
    "com.google.guava:guava:${GUAVA_VERSION}" \
    "com.google.guava:failureaccess:${FAILUREACCESS_VERSION}"

FROM ${BASE_IMAGE} AS distribution

# kics-scan ignore-line
FROM public.ecr.aws/docker/library/python:3.13-slim AS pruned
COPY --from=distribution /opt/spark/jars/ /jars/
COPY packages/infrastructure/docker/spark/prune-jars.py \
     packages/infrastructure/docker/third-party/spark-operator-controller/pruned-jars.txt /tmp/
RUN python -I /tmp/prune-jars.py /jars /tmp/pruned-jars.txt

FROM ${BASE_IMAGE}
USER root
ARG SECURITY_PATCH_EPOCH=local
RUN apt-get update && apt-get upgrade -y \
 && apt-get purge -y linux-libc-dev && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*
RUN rm -rf /opt/spark/jars
COPY --from=pruned --chown=185:185 /jars/ /opt/spark/jars/
# Every Netty jar except netty-tcnative must end up at NETTY_VERSION, and every
# Jackson jar except jackson-annotations at JACKSON_VERSION.
ARG NETTY_VERSION
ARG JACKSON_VERSION
COPY --from=jars /spark-jar-updates/ /tmp/spark-jar-updates/
COPY packages/infrastructure/docker/spark/replace-jars.sh /usr/local/bin/replace-jars.sh
RUN sh /usr/local/bin/replace-jars.sh /opt/spark/jars /tmp/spark-jar-updates \
 && rm -rf /tmp/spark-jar-updates /usr/local/bin/replace-jars.sh \
 && ! ls /opt/spark/jars | grep '^netty-' | grep -v '^netty-tcnative-' \
      | grep -v -- "-${NETTY_VERSION}" \
 && ! ls /opt/spark/jars | grep '^jackson-' | grep -v '^jackson-annotations-' \
      | grep -v -- "-${JACKSON_VERSION}.jar"
COPY --from=operator /src/bin/spark-operator /usr/bin/spark-operator
USER 185:185
