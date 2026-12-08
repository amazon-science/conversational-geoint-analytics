# Flink image for streaming Iceberg ingest jobs
#
# The official Flink image with the connector JARs for Iceberg (JDBC catalog +
# S3 I/O), Kafka and PostgreSQL. It carries no job and no Python: a streaming
# source brings its own job.
#
# Build:
#   docker build -t fangorn-flink:dev -f packages/infrastructure/docker/flink/Dockerfile .

# renovate: datasource=docker depName=flink
ARG FLINK_VERSION=2.1.3
# renovate: datasource=maven depName=org.apache.iceberg:iceberg-aws-bundle registryUrl=https://repo1.maven.org/maven2
ARG ICEBERG_VERSION=1.12.0
# Tied to FLINK_VERSION's major.minor — derived automatically by
# packages/infrastructure/scripts/sync-derived-versions.py, which Renovate
# runs as a postUpgradeTask after bumping FLINK_VERSION.
# NOTE: Iceberg only publishes connectors up to flink-runtime-2.1 as of
# Aug 2026. Do not bump past 2.1 until iceberg-flink-runtime-2.2+ exists
# on Maven Central.
ARG ICEBERG_FLINK_MINOR=2.1
# renovate: datasource=maven depName=org.apache.flink:flink-sql-connector-kafka registryUrl=https://repo1.maven.org/maven2
ARG KAFKA_CONNECTOR_VERSION=4.0.1-2.0
# renovate: datasource=maven depName=org.postgresql:postgresql registryUrl=https://repo1.maven.org/maven2
ARG POSTGRES_JDBC_VERSION=42.7.15
# renovate: datasource=maven depName=org.apache.flink:flink-shaded-hadoop-2-uber registryUrl=https://repo1.maven.org/maven2
ARG HADOOP_UBER_VERSION=2.8.3-10.0

# =============================================================================
# Jars — connector JARs from Maven Central, in a stage of their own
# =============================================================================
# Only the jar versions reach this stage, so the layer cache serves it until one
# changes. Maven Central itself answers the shared CI addresses with 429, so the
# default is Google's Maven Central mirror, which serves the same artifacts and
# checksums.
# kics-scan ignore-line
FROM public.ecr.aws/docker/library/alpine:3.25 AS jars

ARG ICEBERG_VERSION
ARG ICEBERG_FLINK_MINOR
ARG KAFKA_CONNECTOR_VERSION
ARG POSTGRES_JDBC_VERSION
ARG HADOOP_UBER_VERSION
ARG MAVEN_REPOSITORY=https://maven-central.storage-download.googleapis.com/maven2
ARG MAVEN_RETRIES=6

RUN apk add --no-cache curl
COPY packages/infrastructure/docker/maven-jars.sh /usr/local/bin/maven-jars.sh
RUN sh /usr/local/bin/maven-jars.sh /jars \
    "org.apache.iceberg:iceberg-flink-runtime-${ICEBERG_FLINK_MINOR}:${ICEBERG_VERSION}" \
    "org.apache.iceberg:iceberg-aws-bundle:${ICEBERG_VERSION}" \
    "org.apache.flink:flink-shaded-hadoop-2-uber:${HADOOP_UBER_VERSION}" \
    "org.apache.flink:flink-sql-connector-kafka:${KAFKA_CONNECTOR_VERSION}" \
    "org.postgresql:postgresql:${POSTGRES_JDBC_VERSION}"

# =============================================================================
# Base — Flink + connector JARs
# =============================================================================
FROM flink:${FLINK_VERSION}-java17 AS base

ARG FLINK_VERSION

USER root

ARG SECURITY_PATCH_EPOCH=local
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

COPY --from=jars /jars/ /opt/flink/lib/
RUN cp "/opt/flink/opt/flink-s3-fs-hadoop-${FLINK_VERSION}.jar" /opt/flink/lib/

# =============================================================================
# Dev and prod — the same image, under the two targets the bundle ships
# =============================================================================
FROM base AS dev

USER flink

# kics-scan ignore-line
FROM base AS prod

USER flink

LABEL org.opencontainers.image.source="https://github.com/fangorn/fangorn"
LABEL org.opencontainers.image.description="Fangorn Flink streaming runtime"
