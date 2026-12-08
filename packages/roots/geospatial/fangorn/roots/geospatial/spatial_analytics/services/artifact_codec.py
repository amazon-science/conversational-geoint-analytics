"""The companion-artifact format: an object graph as a never-pickled ``.npz``.

Artifacts live under the workspace's own key prefix, where the workspace's
users can also write, so loading one must never run code. They are stored as
a NumPy ``.npz`` archive loaded with ``allow_pickle=False``: every array is a
plain numeric, boolean, datetime or string array, and the object graph around
them is a JSON tree. The tree can only name types in :data:`_TYPES`; each is
rebuilt by setting its stored attributes on a bare instance, never by calling
anything the artifact names. Anything else fails to load.
"""

from __future__ import annotations

import dataclasses
import json
from io import BytesIO
from typing import Any

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.density.grid import KdeGridBounds
from fangorn.roots.geospatial.science.kde.estimator import ProductKDE
from fangorn.roots.geospatial.science.kde.kernels import (
    CompositeCyclicDecayKernel,
    CyclicGaussianKernel,
    CyclicKernel,
    DecayKernel,
    GaussianKernel,
    SpatialKernel,
    VonMisesKernel,
)
from fangorn.roots.geospatial.science.prediction.transition_table import (
    KernelConfig,
    TransitionTable,
)

__all__ = [
    "ArtifactFormatError",
    "decode_artifact",
    "encode_artifact",
]

# Bumped when the tree layout changes incompatibly.
_FORMAT = "fangorn-artifact/1"
_TREE_KEY = "__tree__"
_ARRAY_PREFIX = "a"

# The only types an artifact can hold, by stable name. Plain classes and
# dataclasses are restored by setting their stored attributes on a bare
# instance; NamedTuples are called with their fields.
_TYPES: dict[str, type] = {
    "ProductKDE": ProductKDE,
    "SpatialKernel": SpatialKernel,
    "CyclicKernel": CyclicKernel,
    "DecayKernel": DecayKernel,
    "GaussianKernel": GaussianKernel,
    "VonMisesKernel": VonMisesKernel,
    "CyclicGaussianKernel": CyclicGaussianKernel,
    "CompositeCyclicDecayKernel": CompositeCyclicDecayKernel,
    "KdeGridBounds": KdeGridBounds,
    "KernelConfig": KernelConfig,
    "TransitionTable": TransitionTable,
}
_NAMES = {cls: name for name, cls in _TYPES.items()}

# Derived state rebuilt on load instead of stored: a BallTree is not an array,
# so a fitted spatial kernel is re-fitted from its stored coordinates.
_SKIP_ATTRS: dict[type, frozenset[str]] = {SpatialKernel: frozenset({"_tree"})}


class ArtifactFormatError(ValueError):
    """An object is not a valid companion artifact."""


class _Encoder:
    """Turns an object graph into a JSON tree plus a list of plain arrays."""

    def __init__(self) -> None:
        self.arrays: list[np.ndarray] = []

    def encode(self, obj: Any) -> Any:
        if obj is None or isinstance(obj, (bool, int, float, str)):
            return obj
        if isinstance(obj, np.generic):
            return self.encode(obj.item())
        if isinstance(obj, np.ndarray):
            self.arrays.append(_plain_array(obj))
            return {"$array": len(self.arrays) - 1}
        if isinstance(obj, list):
            return [self.encode(v) for v in obj]
        name = _NAMES.get(type(obj))
        if name is not None:
            return self._encode_typed(obj, name)
        if isinstance(obj, tuple):
            return {"$tuple": [self.encode(v) for v in obj]}
        if isinstance(obj, dict):
            return {"$dict": [[self.encode(k), self.encode(v)] for k, v in obj.items()]}
        raise TypeError(f"Cannot store a {type(obj).__name__} in a companion artifact")

    def _encode_typed(self, obj: Any, name: str) -> dict[str, Any]:
        if isinstance(obj, tuple):  # NamedTuple
            fields = obj._asdict()
        else:
            skip = _SKIP_ATTRS.get(type(obj), frozenset())
            fields = {k: v for k, v in vars(obj).items() if k not in skip}
        return {
            "$type": name,
            "fields": {k: self.encode(v) for k, v in fields.items()},
        }


def _plain_array(arr: np.ndarray) -> np.ndarray:
    """An equivalent array that ``np.load(allow_pickle=False)`` can read.

    Object arrays (string or timestamp columns read through pandas) are the
    only kind that would need pickle; they become fixed-width string or
    ``datetime64`` arrays, which the kernels parse the same way.

    Raises:
        TypeError: If the array mixes values with no plain equivalent.
    """
    if arr.dtype != object:
        return arr
    values = arr.ravel().tolist()
    if all(isinstance(v, str) for v in values):
        return arr.astype(str)
    if all(isinstance(v, (pd.Timestamp, np.datetime64)) for v in values):
        return pd.to_datetime(values).to_numpy().reshape(arr.shape)
    plain = np.asarray(values)
    if plain.dtype == object:
        raise TypeError("Cannot store a mixed object array in a companion artifact")
    return plain.reshape(arr.shape)


class _Decoder:
    """Rebuilds an object graph from a JSON tree and its arrays."""

    def __init__(self, arrays: dict[str, np.ndarray]) -> None:
        self.arrays = arrays

    def decode(self, node: Any) -> Any:
        if node is None or isinstance(node, (bool, int, float, str)):
            return node
        if isinstance(node, list):
            return [self.decode(v) for v in node]
        if not isinstance(node, dict):
            raise ArtifactFormatError("Malformed artifact tree")
        if "$array" in node:
            key = f"{_ARRAY_PREFIX}{node['$array']}"
            if key not in self.arrays:
                raise ArtifactFormatError("Artifact references a missing array")
            return self.arrays[key]
        if "$tuple" in node:
            return tuple(self.decode(v) for v in node["$tuple"])
        if "$dict" in node:
            return {self.decode(k): self.decode(v) for k, v in node["$dict"]}
        if "$type" in node:
            return self._decode_typed(node["$type"], node.get("fields"))
        raise ArtifactFormatError("Malformed artifact tree")

    def _decode_typed(self, name: Any, fields: Any) -> Any:
        cls = _TYPES.get(name) if isinstance(name, str) else None
        if cls is None or not isinstance(fields, dict):
            raise ArtifactFormatError("Artifact names a type that cannot be loaded")
        if any(not isinstance(k, str) or k.startswith("__") for k in fields):
            raise ArtifactFormatError("Artifact has an invalid attribute name")
        values = {k: self.decode(v) for k, v in fields.items()}
        if issubclass(cls, tuple):  # NamedTuple
            return cls(**values)
        if dataclasses.is_dataclass(cls):
            expected = {f.name for f in dataclasses.fields(cls)}
            if not expected <= values.keys():
                raise ArtifactFormatError("Artifact is missing a field")
        obj = cls.__new__(cls)
        # object.__setattr__ also restores frozen dataclasses (KernelConfig).
        for attr, value in values.items():
            object.__setattr__(obj, attr, value)
        if isinstance(obj, SpatialKernel) and hasattr(obj, "_lats"):
            obj.fit(obj._lats, obj._lons)
        elif isinstance(obj, SpatialKernel):
            obj._tree = None
        return obj


def encode_artifact(obj: Any) -> bytes:
    """Serialize ``obj`` to the companion-artifact format.

    Args:
        obj: A value built from ``None``, bools, numbers, strings, NumPy
            arrays and scalars, lists, tuples, dicts, and the types in
            :data:`_TYPES`.

    Returns:
        An ``.npz`` archive.

    Raises:
        TypeError: If ``obj`` holds anything else.
    """
    encoder = _Encoder()
    tree = {"format": _FORMAT, "root": encoder.encode(obj)}
    arrays = {f"{_ARRAY_PREFIX}{i}": a for i, a in enumerate(encoder.arrays)}
    arrays[_TREE_KEY] = np.array(json.dumps(tree))
    buf = BytesIO()
    np.savez_compressed(buf, **arrays)
    return buf.getvalue()


def decode_artifact(data: bytes) -> Any:
    """Rebuild an object from :func:`encode_artifact` output. Never unpickles.

    Args:
        data: The artifact's bytes.

    Returns:
        The stored object.

    Raises:
        ArtifactFormatError: If ``data`` is not a valid artifact (including a
            legacy pickle, which is refused, not loaded).
    """
    try:
        with np.load(BytesIO(data), allow_pickle=False) as archive:
            arrays = {name: archive[name] for name in archive.files}
        tree = json.loads(arrays.pop(_TREE_KEY).item())
    except Exception as e:
        raise ArtifactFormatError("Not a companion artifact") from e
    if not isinstance(tree, dict) or tree.get("format") != _FORMAT:
        raise ArtifactFormatError("Unsupported companion artifact format")
    try:
        return _Decoder(arrays).decode(tree.get("root"))
    except ArtifactFormatError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        raise ArtifactFormatError("Malformed companion artifact") from e
