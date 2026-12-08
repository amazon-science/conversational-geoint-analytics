"""S3 retry strategy for PyIceberg's PyArrow-backed FileIO.

PyArrow's ``S3FileSystem`` defaults to ``AwsStandardS3RetryStrategy(max_attempts=3)``.
Under a burst of S3 throttling — ``AWS Error ... (HTTP status 503) during
CreateMultipartUpload`` (``SlowDown``) — three attempts is not enough, and the
Iceberg write fails the whole tool call (observed on review5:
``Failed to persist results ... CreateMultipartUpload ... 503``). Because these
are transient, retryable throttles, the correct fix is more retries with
backoff, not failing the operation.

PyIceberg wires a custom strategy via the ``s3.retry-strategy-impl`` catalog
property, importing it as ``module.ClassName`` and instantiating with **no
args** (see ``pyiceberg.io.pyarrow._import_retry_strategy``). So this subclass
must be zero-arg constructible and bake in the higher attempt count.

``AwsStandardS3RetryStrategy`` already classifies which errors are retryable
(throttling/5xx/connection) and applies exponential backoff; we only raise the
ceiling.
"""

from __future__ import annotations

from pyarrow.fs import AwsStandardS3RetryStrategy

# 3 (PyArrow default) was insufficient for review-env throttling bursts. 10 with
# the built-in exponential backoff spans tens of seconds — comfortably past a
# transient SlowDown window — while still bounded so a genuinely-down S3 fails
# in reasonable time rather than hanging.
_MAX_ATTEMPTS = 10


class FangornS3RetryStrategy(AwsStandardS3RetryStrategy):
    """Zero-arg S3 retry strategy with a raised attempt ceiling.

    Referenced by fully-qualified path in the ``s3.retry-strategy-impl``
    catalog property so PyIceberg's FileIO retries transient S3 throttles
    (503 SlowDown on multipart upload) instead of failing the write.
    """

    def __init__(self) -> None:
        super().__init__(max_attempts=_MAX_ATTEMPTS)
