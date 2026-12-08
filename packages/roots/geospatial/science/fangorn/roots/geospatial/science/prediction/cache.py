"""Thread-safe LRU cache for TransitionTable instances."""

from __future__ import annotations

import hashlib
import threading
import time

from fangorn.roots.geospatial.science.prediction.transition_table import (
    KernelConfig,
    TransitionTable,
)


class TransitionTableCache:
    """Thread-safe LRU cache for TransitionTable instances.

    Bounded to ``max_size`` entries with a per-entry TTL. Evicts
    least-recently-used entries when full. Thread safety is provided
    by a lock since scoring may run inside a ThreadPoolExecutor.

    Production defaults are set via the roots-geospatial-spatial-analytics config
    (``SpatialAnalyticsConfig.cache_max_size`` / ``cache_ttl_seconds``).
    The defaults here are reasonable fallbacks for direct instantiation
    in tests or scripts.

    Args:
        max_size: Maximum number of cached tables.
        ttl_seconds: Time-to-live per entry in seconds.
    """

    def __init__(self, max_size: int = 4, ttl_seconds: float = 1800) -> None:
        self._max_size = max_size
        self._ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[TransitionTable, float]] = {}
        self._access_order: list[str] = []

    @staticmethod
    def cache_key(
        dataset_location: str,
        step_offset: int,
        bandwidth_km: float,
        kernels: KernelConfig | None = None,
    ) -> str:
        """Generate a deterministic cache key.

        Derived from the dataset S3 path plus every parameter that affects what the table returns,
        so the path acts as a proxy for data identity without hashing the arrays.

        The conditioning kernels are part of the key because they are part of the model: a table
        with bearing conditioning off answers a lookup differently while being structurally
        identical, so omitting them would serve one configuration's table to a caller asking for
        the other.

        Args:
            dataset_location: S3 path the transitions came from.
            step_offset: Observation stride between prediction steps.
            bandwidth_km: Spatial kernel bandwidth.
            kernels: Conditioning kernels, or None for the defaults.

        Returns:
            A hex digest usable as a filename.
        """
        config = kernels or KernelConfig()
        raw = (
            f"{dataset_location}|{step_offset}|{bandwidth_km}"
            f"|{config.bearing_kappa}|{config.speed_sigma}"
            f"|{config.hour_sigma}|{config.dow_sigma}"
        )
        return hashlib.sha256(raw.encode()).hexdigest()

    def get(self, key: str) -> TransitionTable | None:
        """Retrieve a cached table if present and not expired.

        Args:
            key: Cache key from ``cache_key()``.

        Returns:
            The cached TransitionTable, or None on miss/expiry.
        """
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            table, timestamp = entry
            if time.monotonic() - timestamp > self._ttl_seconds:
                del self._entries[key]
                self._access_order.remove(key)
                return None
            self._access_order.remove(key)
            self._access_order.append(key)
            return table

    def put(self, key: str, table: TransitionTable) -> None:
        """Store a table in the cache, evicting LRU if at capacity.

        Args:
            key: Cache key from ``cache_key()``.
            table: The built TransitionTable to cache.
        """
        with self._lock:
            if key in self._entries:
                self._access_order.remove(key)
            elif len(self._entries) >= self._max_size:
                evict_key = self._access_order.pop(0)
                del self._entries[evict_key]
            self._entries[key] = (table, time.monotonic())
            self._access_order.append(key)

    def clear(self) -> None:
        """Remove all cached entries."""
        with self._lock:
            self._entries.clear()
            self._access_order.clear()
