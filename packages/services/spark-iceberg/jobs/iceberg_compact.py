"""Iceberg table maintenance via PySpark.

Two modes controlled by the COMPACT_MODE env var:

  full (default) — rewrite_data_files + expire_snapshots + remove_orphan_files
                   + rewrite_manifests.  Scheduled every 6 hours.
  manifests      — rewrite_manifests only.  Lightweight pass scheduled hourly to
                   keep manifest fan-out low between full compaction runs.

Configuration (env vars):
    ICEBERG_CATALOG_URI      JDBC URI or PostgreSQL DSN for the Iceberg catalog
    ICEBERG_WAREHOUSE        S3 URI for the Iceberg warehouse (s3://bucket/xylem/iceberg)
    ICEBERG_IAM_AUTH         "true" to authenticate to the catalog DB with an RDS
                             IAM token minted at startup instead of a DSN password
                             (review/integ). The token lives ~15 min; the Iceberg
                             JdbcCatalog keeps its pooled connections open for the
                             job, so a run only fails if it has to RECONNECT after
                             expiry — keep ICEBERG_TABLES per run bounded.
    ICEBERG_TABLES           Comma-separated table identifiers (e.g. ais.positions)
    COMPACT_MODE             "full" or "manifests" (default: full)
    TARGET_FILE_SIZE_BYTES   Target data file size after rewrite (default: 268435456 = 256 MB)
    MIN_FILE_SIZE_BYTES      Files below this are candidates for rewrite (default: 67108864 = 64 MB)
    SNAPSHOT_RETAIN_NUM      Number of snapshots to retain (default: 10)
    SNAPSHOT_MAX_AGE_HOURS   Max snapshot age in hours (default: 24)
    ORPHAN_RETENTION_HOURS   Orphan files older than this are deleted (default: 48)
    AWS_REGION               Region for S3FileIO
    AWS_ENDPOINT_URL_S3      S3-compatible endpoint URL for S3FileIO and S3A, which
                             then address buckets by path (default: unset, AWS S3)
    S3A_CREDENTIALS_PROVIDER S3A's credentials provider class (default: the AWS SDK
                             default chain, DefaultCredentialsProvider)
"""

from __future__ import annotations

import logging
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import Field
from pyspark.sql import SparkSession

from fangorn.heartwood.config import BaseLoadableSettings
from fangorn.heartwood.iceberg import IcebergCatalogConfig

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("iceberg-compact")

_TABLE_ID_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*$")


class CompactionConfig(BaseLoadableSettings):
    """Configuration for Iceberg compaction jobs.

    Environment Variables:
        COMPACT_MODE:             "full" or "manifests" (default: full)
        ICEBERG_TABLES:           Comma-separated table identifiers
        TARGET_FILE_SIZE_BYTES:   Target data file size (default: 256 MB)
        MIN_FILE_SIZE_BYTES:      Files below this get rewritten (default: 64 MB)
        SNAPSHOT_RETAIN_NUM:      Snapshots to retain (default: 10)
        SNAPSHOT_MAX_AGE_HOURS:   Max snapshot age (default: 24h)
        ORPHAN_RETENTION_HOURS:   Orphan file retention (default: 48h)
        AWS_ENDPOINT_URL_S3:      S3-compatible endpoint (default: unset, AWS S3)
        S3A_CREDENTIALS_PROVIDER: S3A's credentials provider class (default: the
                                  AWS SDK default chain)

    Iceberg catalog connection (ICEBERG_CATALOG_URI, ICEBERG_WAREHOUSE,
    ICEBERG_REGION) is read by ``IcebergCatalogConfig`` directly.
    """

    compact_mode: Literal["full", "manifests"] = "full"
    iceberg_tables: str = Field(description="Comma-separated table identifiers")

    @property
    def tables(self) -> list[str]:
        """Parse and validate table identifiers."""
        raw = [t.strip() for t in self.iceberg_tables.split(",") if t.strip()]
        for t in raw:
            if not _TABLE_ID_PATTERN.match(t):
                raise ValueError(
                    f"Invalid table identifier '{t}': "
                    "expected namespace.table (alphanumeric + underscore)"
                )
        return raw

    target_file_size_bytes: str = "268435456"
    min_file_size_bytes: str = "67108864"
    snapshot_retain_num: int = 10
    snapshot_max_age_hours: int = 24
    orphan_retention_hours: int = 48
    s3_endpoint: str | None = Field(
        default=None, validation_alias="AWS_ENDPOINT_URL_S3"
    )
    s3a_credentials_provider: str = Field(
        default="software.amazon.awssdk.auth.credentials.DefaultCredentialsProvider",
        min_length=1,
    )


def spark_conf(
    iceberg: IcebergCatalogConfig, config: CompactionConfig
) -> dict[str, str]:
    """Spark settings for the Iceberg catalog and the job's two S3 clients.

    Iceberg's S3FileIO reads and writes the table files, and Hadoop's S3A
    serves the Hadoop-based actions such as ``remove_orphan_files``. With an
    S3-compatible endpoint set, both clients use it and address buckets by
    path, as the platform's other S3 clients do with an endpoint, and S3A signs
    for the Iceberg region. S3FileIO always resolves credentials through the
    AWS SDK default chain: environment keys, web identity, the AWS profile
    (``credential_process`` included), container credentials (EKS Pod
    Identity), then instance metadata. S3A's default provider is the same
    chain, so both clients authenticate as one identity.

    Under ICEBERG_IAM_AUTH the JDBC password is a freshly minted RDS IAM token.
    """
    catalog = f"spark.sql.catalog.{iceberg.catalog_name}"
    jdbc_uri, jdbc_user, jdbc_password = iceberg.jdbc_uri()

    conf = {
        "spark.sql.extensions": (
            "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions"
        ),
        catalog: "org.apache.iceberg.spark.SparkCatalog",
        f"{catalog}.catalog-impl": "org.apache.iceberg.jdbc.JdbcCatalog",
        f"{catalog}.uri": jdbc_uri,
        f"{catalog}.warehouse": iceberg.warehouse,
        f"{catalog}.io-impl": "org.apache.iceberg.aws.s3.S3FileIO",
        f"{catalog}.client.region": iceberg.region,
        "spark.hadoop.fs.s3a.aws.credentials.provider": (
            config.s3a_credentials_provider
        ),
        "spark.hadoop.fs.s3.impl": "org.apache.hadoop.fs.s3a.S3AFileSystem",
    }
    if config.s3_endpoint:
        conf |= {
            f"{catalog}.s3.endpoint": config.s3_endpoint,
            f"{catalog}.s3.path-style-access": "true",
            "spark.hadoop.fs.s3a.endpoint": config.s3_endpoint,
            "spark.hadoop.fs.s3a.endpoint.region": iceberg.region,
            "spark.hadoop.fs.s3a.path.style.access": "true",
        }
    if jdbc_user:
        conf[f"{catalog}.jdbc.user"] = jdbc_user
    if jdbc_password:
        conf[f"{catalog}.jdbc.password"] = jdbc_password
    return conf


def _build_spark_session(
    iceberg: IcebergCatalogConfig, config: CompactionConfig
) -> SparkSession:
    return (
        SparkSession.builder
        .appName("iceberg-compact")
        .config(map=spark_conf(iceberg, config))
        .getOrCreate()
    )


def _ts(hours_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def compact_full(
    spark: SparkSession,
    catalog: str,
    table: str,
    *,
    target_file_size: str,
    min_file_size: str,
    snapshot_retain_num: int,
    snapshot_max_age_hours: int,
    orphan_retention_hours: int,
) -> None:
    fqn = f"{catalog}.{table}"
    logger.info("Full compaction: %s", fqn)

    logger.info(
        "  rewrite_data_files (target=%s, min=%s)", target_file_size, min_file_size
    )
    spark.sql(f"""
        CALL {catalog}.system.rewrite_data_files(
            table => '{fqn}',
            options => map(
                'target-file-size-bytes', '{target_file_size}',
                'min-file-size-bytes', '{min_file_size}',
                'max-file-group-size-bytes', '10737418240'
            )
        )
    """).show(truncate=False)

    older_than = _ts(snapshot_max_age_hours)
    logger.info(
        "  expire_snapshots (retain=%s, older_than=%s)", snapshot_retain_num, older_than
    )
    spark.sql(f"""
        CALL {catalog}.system.expire_snapshots(
            table => '{fqn}',
            older_than => TIMESTAMP '{older_than}',
            retain_last => {snapshot_retain_num}
        )
    """).show(truncate=False)

    orphan_cutoff = _ts(orphan_retention_hours)
    logger.info("  remove_orphan_files (older_than=%s)", orphan_cutoff)
    spark.sql(f"""
        CALL {catalog}.system.remove_orphan_files(
            table => '{fqn}',
            older_than => TIMESTAMP '{orphan_cutoff}'
        )
    """).show(truncate=False)

    logger.info("  rewrite_manifests")
    spark.sql(f"""
        CALL {catalog}.system.rewrite_manifests(
            table => '{fqn}'
        )
    """).show(truncate=False)

    logger.info("Done: %s", fqn)


def compact_manifests(spark: SparkSession, catalog: str, table: str) -> None:
    fqn = f"{catalog}.{table}"
    logger.info("Manifest rewrite: %s", fqn)

    spark.sql(f"""
        CALL {catalog}.system.rewrite_manifests(
            table => '{fqn}'
        )
    """).show(truncate=False)

    logger.info("Done: %s", fqn)


def main() -> None:
    config = CompactionConfig()
    iceberg = IcebergCatalogConfig()
    catalog = iceberg.catalog_name

    logger.info(
        "Iceberg maintenance (mode=%s, tables=%s)", config.compact_mode, config.tables
    )

    spark = _build_spark_session(iceberg, config)
    spark.sparkContext.setLogLevel("WARN")

    if config.compact_mode == "manifests":
        for table in config.tables:
            compact_manifests(spark, catalog, table)
    else:
        for table in config.tables:
            compact_full(
                spark,
                catalog,
                table,
                target_file_size=config.target_file_size_bytes,
                min_file_size=config.min_file_size_bytes,
                snapshot_retain_num=config.snapshot_retain_num,
                snapshot_max_age_hours=config.snapshot_max_age_hours,
                orphan_retention_hours=config.orphan_retention_hours,
            )

    spark.stop()
    logger.info("All tables done")


if __name__ == "__main__":
    main()
