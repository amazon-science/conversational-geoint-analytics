# Keycloak with its Guava jar swapped for the release that fixes it. Keycloak's
# application model names every jar by file, so the new release takes the old
# jar's file name, and kc.sh build indexes its classes again.
ARG BASE_IMAGE
# renovate: datasource=maven depName=com.google.guava:guava registryUrl=https://repo1.maven.org/maven2
ARG GUAVA_VERSION=33.7.2-jre

# kics-scan ignore-line
FROM public.ecr.aws/docker/library/alpine:3.25 AS jars
ARG GUAVA_VERSION
ARG MAVEN_REPOSITORY=https://maven-central.storage-download.googleapis.com/maven2
ARG MAVEN_RETRIES=6
RUN apk add --no-cache curl
COPY packages/infrastructure/docker/maven-jars.sh /usr/local/bin/maven-jars.sh
RUN sh /usr/local/bin/maven-jars.sh /jars "com.google.guava:guava:${GUAVA_VERSION}"

FROM ${BASE_IMAGE}
# A bump (operator-versions.env) changes the ship tag, so the rebuild re-pulls
# BASE_IMAGE and picks up its latest patches.
ARG SECURITY_PATCH_EPOCH=local
ARG GUAVA_VERSION
USER root
COPY --from=jars --chown=1000:0 /jars/guava-${GUAVA_VERSION}.jar /tmp/guava.jar
RUN mv /tmp/guava.jar /opt/keycloak/lib/lib/main/com.google.guava.guava-*.jar
USER 1000
RUN /opt/keycloak/bin/kc.sh build
