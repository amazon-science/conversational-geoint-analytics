"""Build-time check that the Spark image runs the compaction job's stack.

Run by the image build as ``spark-submit image_check.py <SPARK_VERSION>``, with
the jobs directory on ``PYTHONPATH``. It imports the compaction job, so a module
the job needs and the image lacks fails the build. It asserts that spark-submit
gives the venv the PySpark of this Spark release, then writes an Iceberg table
in a local Hadoop catalog and compacts it with ``rewrite_data_files``.

Spark runs as a local cluster with each executor in its own JVM. An executor
fetches the other's shuffle blocks over the network, as separate executor pods
do, instead of reading them from the local disk they share. So the run goes
through Netty's RPC and block transfer between processes, the lz4 shuffle
codec, snappy-compressed Parquet, Spark's Jackson and Iceberg's Spark runtime.
The event log confirms that both executors ran tasks and that shuffle bytes
crossed between them. A Pod round-trips through the fabric8 Kubernetes client's
serializer, which is how the driver's API server requests use Jackson. Last, an
S3A filesystem starts from the job's own S3 settings, pointed at a loopback
endpoint with no bucket probe. Starting loads the job's S3A credentials
provider as a run does, without a request, so a jar that breaks that loading
fails the build.
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path

import iceberg_compact
import pyspark
from pyspark.sql import SparkSession

APPENDS = 4
ROWS_PER_APPEND = 100
EXECUTORS = 2
POD = "apiVersion: v1\nkind: Pod\nmetadata:\n  name: image-check\n"
BUCKET = "image-check"
S3_ENDPOINT = "http://127.0.0.1:9"

assert pyspark.__version__ == sys.argv[1], pyspark.__version__

workdir = tempfile.mkdtemp()
events = Path(workdir, "events")
events.mkdir()
spark = (
    SparkSession.builder
    .master(f"local-cluster[{EXECUTORS},1,1024]")
    .config("spark.ui.enabled", "false")
    .config("spark.log.level", "WARN")
    .config("spark.local.dir", workdir)
    .config("spark.sql.warehouse.dir", f"{workdir}/spark-warehouse")
    .config("spark.io.compression.codec", "lz4")
    .config("spark.shuffle.readHostLocalDisk", "false")
    .config("spark.eventLog.enabled", "true")
    .config("spark.eventLog.dir", events.as_uri())
    .config("spark.eventLog.compress", "false")
    .config("spark.eventLog.rolling.enabled", "false")
    .config(
        "spark.sql.extensions",
        "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions",
    )
    .config("spark.sql.catalog.check", "org.apache.iceberg.spark.SparkCatalog")
    .config("spark.sql.catalog.check.type", "hadoop")
    .config("spark.sql.catalog.check.warehouse", f"file://{workdir}/iceberg")
    .getOrCreate()
)
spark.sql(
    "CREATE TABLE check.db.events (id BIGINT, label STRING) USING iceberg "
    "TBLPROPERTIES ('write.parquet.compression-codec'='snappy')"
)
for i in range(APPENDS):
    start = i * ROWS_PER_APPEND
    (
        spark
        .range(start, start + ROWS_PER_APPEND, numPartitions=EXECUTORS)
        .selectExpr("id", "cast(id AS STRING) AS label")
        .repartition(EXECUTORS)
        .writeTo("check.db.events")
        .append()
    )
files_before = spark.table("check.db.events.files").count()
spark.sql(
    "CALL check.system.rewrite_data_files("
    "table => 'check.db.events', options => map('min-input-files', '2'))"
)
files_after = spark.table("check.db.events.files").count()
rows = spark.table("check.db.events").count()

k8s = spark.sparkContext._jvm.io.fabric8.kubernetes.client.utils
serialization = k8s.KubernetesSerialization()
pod = serialization.unmarshal(serialization.asJson(serialization.unmarshal(POD)))
pod_name = pod.getMetadata().getName()

s3_settings = iceberg_compact.spark_conf(
    iceberg_compact.IcebergCatalogConfig(
        catalog_uri=f"jdbc:postgresql://127.0.0.1/{BUCKET}",
        warehouse=f"s3://{BUCKET}/xylem/iceberg",
        ICEBERG_REGION="us-east-1",
    ),
    iceberg_compact.CompactionConfig(
        iceberg_tables="", AWS_ENDPOINT_URL_S3=S3_ENDPOINT
    ),
)
jvm = spark.sparkContext._jvm
s3a_conf = jvm.org.apache.hadoop.conf.Configuration(
    spark.sparkContext._jsc.hadoopConfiguration()
)
for key, value in s3_settings.items():
    if key.startswith("spark.hadoop."):
        s3a_conf.set(key.removeprefix("spark.hadoop."), value)
s3a_conf.set("fs.s3a.bucket.probe", "0")
s3a = jvm.org.apache.hadoop.fs.s3a.S3AFileSystem()
s3a.initialize(jvm.java.net.URI(f"s3a://{BUCKET}"), s3a_conf)
s3a_credentials = s3a.getS3AInternals().shareCredentials("image-check")
s3a_providers = s3a_credentials.toString()
s3a_credentials.close()
s3a.close()
s3a_provider = s3_settings["spark.hadoop.fs.s3a.aws.credentials.provider"]
spark.stop()

task_ends = [
    event
    for log in events.iterdir()
    for event in map(json.loads, log.read_text().splitlines())
    if event["Event"] == "SparkListenerTaskEnd"
]
executors = {event["Task Info"]["Executor ID"] for event in task_ends}
remote_bytes = sum(
    event["Task Metrics"]["Shuffle Read Metrics"]["Remote Bytes Read"]
    for event in task_ends
)
shutil.rmtree(workdir)

assert rows == APPENDS * ROWS_PER_APPEND, rows
assert files_after < files_before, (files_before, files_after)
assert len(executors) == EXECUTORS, executors
assert remote_bytes > 0, remote_bytes
assert pod_name == "image-check", pod_name
assert s3a_provider.rsplit(".", 1)[-1] in s3a_providers, s3a_providers
print(
    f"image check: {rows} rows, {files_before} data files compacted to "
    f"{files_after}, tasks on {len(executors)} executors, {remote_bytes} shuffle "
    f"bytes fetched between them, pod {pod_name} through fabric8, S3A "
    f"credentials from {s3a_provider}"
)
