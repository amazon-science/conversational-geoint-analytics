"""Model loading and caching for in-process batch scoring.

Downloads MLflow model artifacts from S3 and caches the fitted
estimator in memory. Supports sklearn and xgboost frameworks.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from fangorn.heartwood.aws import aws_client, download_to_path
from fangorn.heartwood.logging import logger


@dataclass(frozen=True)
class CachedModel:
    """A loaded model with its metadata."""

    model: Any
    framework: str
    loaded_at: float = field(default_factory=time.time)


class ModelLoader:
    """Downloads and caches ML models from S3 MLflow artifacts."""

    def __init__(
        self,
        cache_ttl_s: float = 600.0,
        max_cache_entries: int = 10,
    ) -> None:
        self._cache: dict[str, CachedModel] = {}
        self._cache_ttl_s = cache_ttl_s
        self._max_cache_entries = max_cache_entries

    async def load(self, model_uri: str, framework: str = "sklearn") -> CachedModel:
        """Load a model from S3, returning from cache if available.

        Args:
            model_uri: S3 URI of the MLflow model artifact root.
            framework: Model framework ("sklearn" or "xgboost").

        Returns:
            CachedModel with the fitted estimator.

        Raises:
            ValueError: If model_uri is not an S3 URI or framework unsupported.
            RuntimeError: If model download or deserialization fails.
        """
        self._evict_stale()

        cached = self._cache.get(model_uri)
        if cached is not None:
            logger.debug(f"Model cache hit: {model_uri}")
            return cached

        logger.info(f"Loading model from {model_uri} (framework={framework})")
        model = await self._download_and_load(model_uri, framework)
        entry = CachedModel(model=model, framework=framework)
        self._cache[model_uri] = entry
        return entry

    async def _download_and_load(self, model_uri: str, framework: str) -> Any:
        parsed = urllib.parse.urlparse(model_uri)
        if parsed.scheme != "s3" or not parsed.netloc:
            raise ValueError(f"model_uri must be an s3:// URI, got: {model_uri}")

        bucket = parsed.netloc
        prefix = parsed.path.lstrip("/").rstrip("/")

        tmp_dir = tempfile.mkdtemp(prefix="fangorn_model_")
        try:
            await self._download_s3_prefix(bucket, prefix, tmp_dir)
            return self._deserialize(tmp_dir, framework)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def _download_s3_prefix(
        self, bucket: str, prefix: str, dest_dir: str
    ) -> None:
        # The trailing slash keeps ``.../m-1`` from also matching sibling
        # prefixes such as ``.../m-10/`` (S3 prefixes are plain string
        # prefixes, not directories).
        list_prefix = f"{prefix}/"
        async with aws_client("s3") as s3:
            paginator = s3.get_paginator("list_objects_v2")
            async for page in paginator.paginate(Bucket=bucket, Prefix=list_prefix):
                for obj in page.get("Contents", []):
                    key = obj["Key"]
                    rel_path = key[len(list_prefix) :].lstrip("/")
                    # Skip the prefix itself and directory-marker keys.
                    if not rel_path or key.endswith("/"):
                        continue
                    local_path = os.path.join(dest_dir, rel_path)
                    os.makedirs(os.path.dirname(local_path), exist_ok=True)
                    await download_to_path(s3, bucket=bucket, key=key, path=local_path)

    @staticmethod
    def _deserialize(local_path: str, framework: str) -> Any:
        if framework == "sklearn":
            import mlflow.sklearn  # noqa: PLC0415

            return mlflow.sklearn.load_model(local_path)
        elif framework == "xgboost":
            import mlflow.xgboost  # noqa: PLC0415

            return mlflow.xgboost.load_model(local_path)
        else:
            raise ValueError(
                f"Unsupported framework: {framework}. Use 'sklearn' or 'xgboost'."
            )

    def _evict_stale(self) -> None:
        """Remove expired cache entries and enforce size limit."""
        now = time.time()
        expired = [
            uri
            for uri, entry in self._cache.items()
            if (now - entry.loaded_at) > self._cache_ttl_s
        ]
        for uri in expired:
            del self._cache[uri]
            logger.debug(f"Evicted stale model: {uri}")

        while len(self._cache) > self._max_cache_entries:
            oldest_uri = min(self._cache, key=lambda k: self._cache[k].loaded_at)
            del self._cache[oldest_uri]
            logger.debug(f"Evicted model (cache full): {oldest_uri}")

    def clear(self) -> None:
        """Clear the entire model cache."""
        self._cache.clear()
