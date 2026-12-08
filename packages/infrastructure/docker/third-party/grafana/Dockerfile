# Grafana with only the bundled plugins the observability chart's datasources
# use: tempo, cloudwatch and grafana-x-ray-datasource. Grafana 13.3 doesn't
# bundle X-Ray, so that name keeps nothing today. Grafana builds each bundled
# plugin separately, and the unused ones carry their own Go CVEs.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
# A bump (operator-versions.env) changes the ship tag, so the rebuild re-pulls
# BASE_IMAGE and picks up its latest patches.
ARG SECURITY_PATCH_EPOCH=local
USER root
RUN find /usr/share/grafana/data/plugins-bundled -mindepth 1 -maxdepth 1 \
      ! -name tempo ! -name cloudwatch ! -name grafana-x-ray-datasource \
      -exec rm -rf {} +
USER 472
