# PySpark image for Iceberg compaction jobs
#
# Based on the official Apache Spark image with Python 3.13 via uv. Bundles
# the Iceberg Spark runtime, AWS bundle, and PostgreSQL driver JARs so the
# job can talk to S3 (data files) and the JDBC Iceberg catalog, and removes the
# Spark modules the jobs never run (pruned-jars.txt).
#
# Build:
#   docker build -t fangorn-spark:dev -f packages/infrastructure/docker/spark/Dockerfile .

# renovate: datasource=docker depName=apache/spark
ARG SPARK_VERSION=4.1.4
# Scala major.minor — pinned by Spark's Scala build. Derived automatically
# by packages/infrastructure/scripts/sync-derived-versions.py from the
# SPARK_TO_SCALA table; extend that table when Spark ships a new Scala build.
ARG SCALA_VERSION=2.13
# renovate: datasource=maven depName=org.apache.iceberg:iceberg-aws-bundle registryUrl=https://repo1.maven.org/maven2
ARG ICEBERG_VERSION=1.12.0
# Tied to SPARK_VERSION's major.minor — derived automatically by
# packages/infrastructure/scripts/sync-derived-versions.py.
# NOTE: Iceberg only publishes connectors up to spark-runtime-4.1 as of
# Aug 2026. Do not bump past 4.1 until iceberg-spark-runtime-4.2+ exists
# on Maven Central.
ARG ICEBERG_SPARK_MINOR=4.1
# renovate: datasource=maven depName=org.postgresql:postgresql registryUrl=https://repo1.maven.org/maven2
ARG POSTGRES_JDBC_VERSION=42.7.15
# Spark 4.0.x bundles Hadoop 3.4.1 client — its S3A filesystem moved to the
# AWS Java SDK v2 (software.amazon.awssdk) and now needs classes like
# `software.amazon.awssdk.transfer.s3.model.ObjectTransfer`. The v1
# `aws-java-sdk-bundle` does NOT contain those, so we ship the v2 uber bundle.
# renovate: datasource=maven depName=org.apache.hadoop:hadoop-aws registryUrl=https://repo1.maven.org/maven2
ARG HADOOP_VERSION=3.5.0
# Must equal the AWS SDK that iceberg-aws-bundle ships unshaded (Iceberg's
# gradle/libs.versions.toml `awssdk-bom`; 2.54.17 for Iceberg 1.12.0). That
# bundle is first on the classpath, so it serves the core SDK classes and this
# jar fills only what it lacks (S3TransferManager); any other version splits
# one SDK across two releases. Move it with ICEBERG_VERSION, never alone.
# renovate: datasource=maven depName=software.amazon.awssdk:bundle registryUrl=https://repo1.maven.org/maven2
ARG AWS_SDK_V2_VERSION=2.54.17
# Newer patch releases of jars the Spark distribution bundles; replace-jars.sh
# swaps each for the distribution's copy. Renovate moves them by patch only.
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
# Every Jackson module Spark ships moves together: jackson-module-scala accepts
# only a databind of its own minor. jackson-annotations has had no patch
# releases since 2.20, so the distribution's copy stays.
# renovate: datasource=maven depName=com.fasterxml.jackson.core:jackson-databind registryUrl=https://repo1.maven.org/maven2
ARG JACKSON_VERSION=2.21.8

# uv comes from the PyPI release the root `uv==` pin names, so Renovate moves
# both on one release-age clock (uv-toolchain group).
# renovate: datasource=pypi depName=uv versioning=pep440
ARG UV_VERSION=0.13.10
FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

# =============================================================================
# Jars — connector JARs from Maven Central, in a stage of their own
# =============================================================================
# Only the jar versions reach this stage, so the layer cache serves it until one
# changes. Maven Central itself answers the shared CI addresses with 429, so the
# default is Google's Maven Central mirror, which serves the same artifacts and
# checksums.
# kics-scan ignore-line
FROM public.ecr.aws/docker/library/alpine:3.25 AS jars

ARG SCALA_VERSION
ARG ICEBERG_VERSION
ARG ICEBERG_SPARK_MINOR
ARG POSTGRES_JDBC_VERSION
ARG HADOOP_VERSION
ARG AWS_SDK_V2_VERSION
ARG NETTY_VERSION
ARG SNAPPY_VERSION
ARG ZOOKEEPER_VERSION
ARG LZ4_VERSION
ARG JACKSON_VERSION
ARG MAVEN_REPOSITORY=https://maven-central.storage-download.googleapis.com/maven2
ARG MAVEN_RETRIES=6

RUN apk add --no-cache curl
COPY packages/infrastructure/docker/maven-jars.sh /usr/local/bin/maven-jars.sh
RUN sh /usr/local/bin/maven-jars.sh /jars \
    "org.apache.iceberg:iceberg-spark-runtime-${ICEBERG_SPARK_MINOR}_${SCALA_VERSION}:${ICEBERG_VERSION}" \
    "org.apache.iceberg:iceberg-aws-bundle:${ICEBERG_VERSION}" \
    "org.postgresql:postgresql:${POSTGRES_JDBC_VERSION}" \
    "org.apache.hadoop:hadoop-aws:${HADOOP_VERSION}" \
    "software.amazon.awssdk:bundle:${AWS_SDK_V2_VERSION}"
RUN sh /usr/local/bin/maven-jars.sh /spark-jar-updates \
    "io.netty:netty-all:${NETTY_VERSION}" \
    "io.netty:netty-buffer:${NETTY_VERSION}" \
    "io.netty:netty-codec:${NETTY_VERSION}" \
    "io.netty:netty-codec-base:${NETTY_VERSION}" \
    "io.netty:netty-codec-classes-quic:${NETTY_VERSION}" \
    "io.netty:netty-codec-compression:${NETTY_VERSION}" \
    "io.netty:netty-codec-dns:${NETTY_VERSION}" \
    "io.netty:netty-codec-http:${NETTY_VERSION}" \
    "io.netty:netty-codec-http2:${NETTY_VERSION}" \
    "io.netty:netty-codec-http3:${NETTY_VERSION}" \
    "io.netty:netty-codec-marshalling:${NETTY_VERSION}" \
    "io.netty:netty-codec-native-quic:${NETTY_VERSION}:linux-aarch_64" \
    "io.netty:netty-codec-native-quic:${NETTY_VERSION}:linux-x86_64" \
    "io.netty:netty-codec-native-quic:${NETTY_VERSION}:osx-aarch_64" \
    "io.netty:netty-codec-native-quic:${NETTY_VERSION}:osx-x86_64" \
    "io.netty:netty-codec-native-quic:${NETTY_VERSION}:windows-x86_64" \
    "io.netty:netty-codec-protobuf:${NETTY_VERSION}" \
    "io.netty:netty-codec-socks:${NETTY_VERSION}" \
    "io.netty:netty-common:${NETTY_VERSION}" \
    "io.netty:netty-handler:${NETTY_VERSION}" \
    "io.netty:netty-handler-proxy:${NETTY_VERSION}" \
    "io.netty:netty-resolver:${NETTY_VERSION}" \
    "io.netty:netty-resolver-dns:${NETTY_VERSION}" \
    "io.netty:netty-transport:${NETTY_VERSION}" \
    "io.netty:netty-transport-classes-epoll:${NETTY_VERSION}" \
    "io.netty:netty-transport-classes-io_uring:${NETTY_VERSION}" \
    "io.netty:netty-transport-classes-kqueue:${NETTY_VERSION}" \
    "io.netty:netty-transport-native-epoll:${NETTY_VERSION}:linux-aarch_64" \
    "io.netty:netty-transport-native-epoll:${NETTY_VERSION}:linux-riscv64" \
    "io.netty:netty-transport-native-epoll:${NETTY_VERSION}:linux-x86_64" \
    "io.netty:netty-transport-native-io_uring:${NETTY_VERSION}:linux-aarch_64" \
    "io.netty:netty-transport-native-io_uring:${NETTY_VERSION}:linux-riscv64" \
    "io.netty:netty-transport-native-io_uring:${NETTY_VERSION}:linux-x86_64" \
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
    "com.fasterxml.jackson.module:jackson-module-scala_${SCALA_VERSION}:${JACKSON_VERSION}"

# =============================================================================
# Base — Spark + Python 3.13 (via uv) + connector JARs + Heartwood
# =============================================================================
# The variant without Python: the jobs run on the CPython uv installs below,
# and the -python3 variant only adds apt's python3 and pip.
# kics-scan ignore-line
FROM apache/spark:${SPARK_VERSION}-scala${SCALA_VERSION}-java17-ubuntu AS base

USER root

ARG SECURITY_PATCH_EPOCH=local
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /uvx /usr/local/bin/

ENV UV_PYTHON_INSTALL_DIR=/opt/python
ENV VIRTUAL_ENV=/opt/spark/pyvenv
ENV PATH="/opt/spark/pyvenv/bin:$PATH"
ENV PYSPARK_PYTHON="/opt/spark/pyvenv/bin/python"
ENV PYSPARK_DRIVER_PYTHON="/opt/spark/pyvenv/bin/python"

# The jobs run from the venv, which has no pip. The interpreter uv installs
# brings its own, marked externally managed; nothing uses it.
RUN uv venv --python 3.13 "$VIRTUAL_ENV" && \
    uv pip uninstall --python "$(uv python find --system 3.13)" \
        --break-system-packages pip && \
    chmod -R a+rX /opt/python "$VIRTUAL_ENV"

# Install heartwood + spark-iceberg from workspace paths. PySpark is not
# installed: the jobs use the one in ${SPARK_HOME}/python. --no-sources tells
# uv to ignore the `heartwood = { workspace = true }` directive (there's no
# workspace in the build context) and resolve it from the sibling path we pass
# in the same command.
COPY src/heartwood/ /tmp/heartwood/
COPY packages/services/spark-iceberg/ /tmp/spark-iceberg/
# kics-scan ignore-line
RUN uv pip install --no-cache --no-sources /tmp/heartwood/ /tmp/spark-iceberg/ && \
    rm -rf /tmp/heartwood /tmp/spark-iceberg

# Remove the distribution's jars for the Spark modules the jobs never run. A
# name the distribution doesn't ship fails the build (see prune-jars.py).
COPY packages/infrastructure/docker/spark/prune-jars.py \
     packages/infrastructure/docker/spark/pruned-jars.txt /tmp/
RUN python -I /tmp/prune-jars.py "${SPARK_HOME}/jars" /tmp/pruned-jars.txt && \
    rm /tmp/prune-jars.py /tmp/pruned-jars.txt

# Drop JARs into $SPARK_HOME/jars so the driver + executors both pick them up.
COPY --from=jars /jars/ ${SPARK_HOME}/jars/

# Swap the distribution's jars for the newer patch releases. Every Netty jar
# except netty-tcnative must end up at NETTY_VERSION, and every Jackson jar
# except jackson-annotations at JACKSON_VERSION.
ARG NETTY_VERSION
ARG JACKSON_VERSION
COPY --from=jars /spark-jar-updates/ /tmp/spark-jar-updates/
COPY packages/infrastructure/docker/spark/replace-jars.sh /usr/local/bin/replace-jars.sh
RUN sh /usr/local/bin/replace-jars.sh "${SPARK_HOME}/jars" /tmp/spark-jar-updates && \
    rm -rf /tmp/spark-jar-updates /usr/local/bin/replace-jars.sh && \
    ! ls "${SPARK_HOME}/jars" | grep '^netty-' | grep -v '^netty-tcnative-' \
        | grep -v -- "-${NETTY_VERSION}" && \
    ! ls "${SPARK_HOME}/jars" | grep '^jackson-' | grep -v '^jackson-annotations-' \
        | grep -v -- "-${JACKSON_VERSION}.jar"

# =============================================================================
# Prod — job code baked into a location Spark Operator can reference
# =============================================================================
# kics-scan ignore-line
FROM base AS prod

COPY packages/services/spark-iceberg/jobs/ /opt/spark/jobs/

# Fail the build, not the first scheduled run, if the job's stack doesn't work
# (see image_check.py). SPARK_LOCAL_IP keeps the check's local cluster, which
# has no authentication, listening on loopback only.
ARG SPARK_VERSION
COPY packages/infrastructure/docker/spark/image_check.py /tmp/image_check.py
RUN SPARK_LOCAL_IP=127.0.0.1 PYTHONDONTWRITEBYTECODE=1 \
        PYTHONPATH=/opt/spark/jobs \
        "${SPARK_HOME}/bin/spark-submit" /tmp/image_check.py "${SPARK_VERSION}" && \
    rm -rf /tmp/image_check.py /tmp/hsperfdata_root "${SPARK_HOME}/work"

# Spark Operator needs the driver/executor to be able to write to /tmp etc.
USER 185

LABEL org.opencontainers.image.source="https://github.com/fangorn/fangorn"
LABEL org.opencontainers.image.description="Fangorn PySpark Iceberg Compaction"
