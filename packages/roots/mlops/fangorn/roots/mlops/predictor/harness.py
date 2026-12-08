"""Predictor harness — source loading, introspection, and KServe model wrappers.

Three deployment shapes reach this harness, all on the same image:

* **Stateless compute** — ``ml.deploy(code=...)``. Source only; the module's
  ``predict`` is the whole capability.
* **Model-backed compute** — ``ml.deploy(code=..., model_uri=...)``. Source
  *plus* a trained MLflow artifact. The harness loads the artifact and binds
  it to the module as ``model`` before the module is introspected, so the
  agent's ``predict`` calls ``model.predict(...)`` and never loads anything
  itself. This is what lets feature engineering ship with the model: the
  module's ``predict`` derives features from raw input and hands them to
  ``model``, so one endpoint holds the whole pipeline.
* Raw ``model_uri`` deployments never come here — they run on KServe's
  built-in framework runtimes.

The artifact is deserialized WITHOUT mlflow. This image deliberately excludes
it (see the predictor requirements.txt); we read ``MLmodel`` for the flavor's
pickled-model filename and unpickle it directly, which is exactly what
``mlflow.sklearn._load_model_from_local_file`` does under the hood.
"""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import io
import os
import pickle  # nosec B403 -- artifact is workspace-scoped and platform-written
import sys
import tempfile
import types
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

import boto3
import kserve
import yaml
from botocore.config import Config as BotoConfig
from kserve.errors import InferenceError

# Env the deploy tool sets for a model-backed compute deployment.
MODEL_URI_ENV = "FANGORN_MODEL_URI"
# S3 prefix the endpoint is allowed to read data from. Defense in depth against
# a caller passing an arbitrary location in the request body — the capabilities
# server validates first, but this endpoint is also reachable in-cluster.
WORKSPACE_PREFIX_ENV = "FANGORN_WORKSPACE_PREFIX"

# MLflow flavors we can unpickle. Each stores its artifact filename under
# ``pickled_model``; the value is a path relative to the artifact root.
_PICKLED_FLAVORS = ("sklearn", "xgboost", "lightgbm")

# Key the caller adds to a dataset handle to carry a presigned GET for the
# location it has already validated. Duplicated from
# ``roots/capabilities/dataset_access.py`` because this image copies only
# ``roots/predictor/`` and cannot import the rest of roots; a unit test pins the
# two spellings together.
DATASET_URL_KEY = "url"

# Timeout for a request-path dataset fetch. A read here is not a control-plane
# call, so the budget is generous — but finite: the predict callable runs on a
# worker thread (see :func:`_predict_instances`) and a hung socket would hold
# that thread, and the request, indefinitely.
_DATASET_READ_TIMEOUT_S = 120


def _url_targets_location(url: str, location: str) -> bool:
    """Whether ``url`` is an S3 URL addressing exactly ``location``'s object.

    The URL and the location arrive in the same request body, so validating the
    location alone leaves the *fetch* unconstrained. Without this binding, a
    direct in-cluster POST could pair a location inside the workspace — which
    passes :func:`validate_data_location` — with a URL pointing anywhere, and
    the pod would fetch that host (an SSRF with the request as its trigger) and
    then score the bytes it returned as though they were the object the
    boundary check had approved.

    Accepts only the two addressing styles botocore emits for
    ``generate_presigned_url`` — virtual-hosted
    (``https://<bucket>.s3.<region>.amazonaws.com/<key>``) and path-style
    (``https://s3.<region>.amazonaws.com/<bucket>/<key>``). The bucket and key
    come from the validated location and the host must end in
    ``.amazonaws.com``, so a domain that merely *begins* with the bucket name
    (``my-bucket.attacker.example``) does not match.

    Args:
        url: The presigned URL from the request.
        location: The already-validated ``s3://`` location it claims to serve.
    """
    parsed_location = urllib.parse.urlparse(location)
    bucket = parsed_location.netloc
    key = parsed_location.path.lstrip("/")
    if not bucket or not key:
        return False

    parsed_url = urllib.parse.urlparse(url)
    host = (parsed_url.hostname or "").lower()
    if not host.endswith(".amazonaws.com"):
        return False
    # botocore percent-encodes the key into the path, so compare decoded: an
    # encoded-but-identical key matches, and an encoded traversal does not.
    path = urllib.parse.unquote(parsed_url.path).lstrip("/")

    lower_bucket = bucket.lower()
    if path == key and host.startswith((f"{lower_bucket}.s3.", f"{lower_bucket}.s3-")):
        return True
    return path == f"{bucket}/{key}" and host.startswith(("s3.", "s3-"))


def _fetch_dataset_bytes(url: str, location: str) -> bytes:
    """Fetch a presigned dataset object over plain HTTP.

    Credential-free by design. This pod's role grants no read on the workspace
    data prefix — the caller presigns the one location it validated, so a
    capability's own code cannot widen its reach by calling S3 directly. That
    turns the workspace boundary from a check this image is trusted to perform
    into one it is incapable of bypassing.

    Takes the location as well as the URL so the binding between them cannot be
    skipped: the only way to reach ``urlopen`` from here is to name the object
    the URL is supposed to serve.

    Args:
        url: A presigned ``https://`` URL.
        location: The validated ``s3://`` location the URL must address.

    Returns:
        The object's bytes.

    Raises:
        ValueError: If ``url`` is not ``https://`` — checked rather than passed
            through, since ``urlopen`` also opens ``file://``, which would make
            a request-supplied URL a local-file read primitive — or if it does
            not address ``location`` (see :func:`_url_targets_location`).
    """
    if not url.startswith("https://"):
        raise ValueError(
            f"dataset url must be an https:// presigned URL, got: {url[:40]!r}"
        )
    if not _url_targets_location(url, location):
        raise ValueError(
            f"dataset url does not address {location}; refusing to fetch it. "
            "The presigned URL must point at the same S3 object as the location "
            "this endpoint validated — a URL for anything else would have this "
            "capability score data the workspace check never approved."
        )
    with urllib.request.urlopen(  # nosec B310 -- scheme and target checked above
        url, timeout=_DATASET_READ_TIMEOUT_S
    ) as response:
        return response.read()


def resolve_source(storage_uri: str) -> str:
    """Resolve predictor.py from STORAGE_URI.

    KServe's storage initializer downloads S3 artifacts to a local path
    before the main container starts. When that happens, STORAGE_URI is
    rewritten to the local mount (e.g., /mnt/models). Handle both cases.
    """
    if not storage_uri.startswith("s3://"):
        local_path = os.path.join(storage_uri, "predictor.py")
        if os.path.isfile(local_path):
            return local_path
        if os.path.isfile(storage_uri):
            return storage_uri
        raise ValueError(
            f"STORAGE_URI is a local path but predictor.py not found at: {local_path}"
        )

    parts = storage_uri.replace("s3://", "").rstrip("/").split("/", 1)
    bucket = parts[0]
    prefix = parts[1] if len(parts) > 1 else ""

    key = f"{prefix}/predictor.py" if not prefix.endswith(".py") else prefix

    s3 = boto3.client("s3", config=BotoConfig(connect_timeout=10, read_timeout=30))
    tmp_dir = tempfile.mkdtemp(prefix="predictor_")
    local_path = os.path.join(tmp_dir, "predictor.py")
    s3.download_file(bucket, key, local_path)
    return local_path


def load_module(path: str) -> types.ModuleType:
    """Load a Python module from a file path."""
    spec = importlib.util.spec_from_file_location("predictor_module", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load module from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["predictor_module"] = module
    spec.loader.exec_module(module)
    return module


def _download_prefix(bucket: str, prefix: str, dest_dir: str) -> None:
    """Download every object under ``prefix`` into ``dest_dir``, preserving
    relative paths so ``MLmodel`` and the model file keep their layout."""
    s3 = boto3.client("s3", config=BotoConfig(connect_timeout=10, read_timeout=60))
    paginator = s3.get_paginator("list_objects_v2")
    found = False
    # Listing ``prefix/`` keeps ``.../m-1`` from also matching ``.../m-10/``.
    list_prefix = f"{prefix.rstrip('/')}/"
    for page in paginator.paginate(Bucket=bucket, Prefix=list_prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            rel = key[len(list_prefix) :].lstrip("/")
            if not rel or key.endswith("/"):
                continue
            local_path = os.path.join(dest_dir, rel)
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            s3.download_file(bucket, key, local_path)
            found = True
    if not found:
        raise ValueError(f"No objects found under s3://{bucket}/{prefix}")


def _pickled_model_path(artifact_dir: str) -> str:
    """Return the path to the pickled model file inside an MLflow artifact dir.

    Reads ``MLmodel`` and takes the first known flavor's ``pickled_model``
    entry, which is how MLflow itself locates the file. Falls back to a
    conventional ``model.pkl`` when the yaml is unreadable or the flavor is
    one we don't know — better to attempt the load and fail on the unpickle
    (with the real error) than to refuse a valid artifact.
    """
    mlmodel_path = os.path.join(artifact_dir, "MLmodel")
    if os.path.isfile(mlmodel_path):
        with open(mlmodel_path) as fh:
            doc = yaml.safe_load(fh) or {}
        flavors = doc.get("flavors") or {}
        for flavor in _PICKLED_FLAVORS:
            conf = flavors.get(flavor) or {}
            filename = conf.get("pickled_model")
            if filename:
                return os.path.join(artifact_dir, filename)
    return os.path.join(artifact_dir, "model.pkl")


def load_model_artifact(model_uri: str) -> object:
    """Download and deserialize an MLflow model artifact from S3.

    Deliberately avoids mlflow — this image doesn't ship it. The training
    path logs with ``SERIALIZATION_FORMAT_CLOUDPICKLE``, and a cloudpickle
    payload unpickles with stdlib ``pickle`` as long as cloudpickle is
    importable for any by-value classes it embedded (it is; see the
    predictor requirements). That by-value embedding is the reason a
    feature-engineering transformer defined in the training script survives
    the trip to serving at all.

    Raises:
        ValueError: If ``model_uri`` isn't an ``s3://`` URI or the prefix
            holds no objects.
    """
    parsed = urllib.parse.urlparse(model_uri)
    if parsed.scheme != "s3" or not parsed.netloc:
        raise ValueError(f"{MODEL_URI_ENV} must be an s3:// URI, got: {model_uri}")

    # cloudpickle registers the reducers stdlib pickle needs to reconstruct
    # by-value classes. Importing it is what makes the load work; the name
    # is unused.
    import cloudpickle  # noqa: F401, PLC0415

    bucket = parsed.netloc
    prefix = parsed.path.lstrip("/").rstrip("/")
    artifact_dir = tempfile.mkdtemp(prefix="fangorn_model_")
    _download_prefix(bucket, prefix, artifact_dir)

    model_path = _pickled_model_path(artifact_dir)
    if not os.path.isfile(model_path):
        raise ValueError(
            f"No pickled model file found in artifact {model_uri} "
            f"(looked for {os.path.basename(model_path)})"
        )
    with open(model_path, "rb") as fh:
        return pickle.load(fh)  # nosec B301 -- platform-written artifact


def bind_model(module: types.ModuleType, model: object) -> None:
    """Attach a loaded model to the predictor module as ``model``.

    Module-level rather than constructor-injected: :class:`ClassPredictor`
    instantiates the predictor class with no arguments, so a class-based
    predictor reads ``model`` off its defining module's globals.
    """
    module.model = model  # type: ignore[attr-defined]


def workspace_prefix() -> str | None:
    """The S3 prefix this endpoint may read request-supplied data from."""
    value = (os.environ.get(WORKSPACE_PREFIX_ENV) or "").strip()
    return value or None


def validate_data_location(location: str, prefix: str | None = None) -> str:
    """Check a request-supplied dataset location before the predictor reads it.

    The endpoint pod carries workspace AWS credentials, so an unvalidated
    ``location`` from the request body is a read primitive for everything
    those credentials reach. The capabilities server validates first; this is
    the second gate, because the endpoint is also reachable in-cluster
    without going through it.

    Fails CLOSED when no prefix is configured: an unbounded read is worse than
    a refused one, and the deploy tool omits ``FANGORN_WORKSPACE_PREFIX`` only
    when its own bucket is unset, which is a misconfiguration rather than a
    mode. Compute-only predictors never reach here, so nothing legitimate
    depends on the permissive branch.

    Args:
        location: The ``s3://`` URI from the request.
        prefix: Allowed prefix; defaults to :func:`workspace_prefix`.

    Returns:
        The location, unchanged, when it is allowed.

    Raises:
        ValueError: If the scheme isn't ``s3://``, the location falls outside
            the workspace prefix, or no prefix is configured at all.
    """
    if not isinstance(location, str) or not location.startswith("s3://"):
        raise ValueError(
            f"dataset location must be an s3:// URI, got: {location!r}. The "
            "training and serving pods share no filesystem, so a local path "
            "is unreadable here."
        )
    allowed = prefix if prefix is not None else workspace_prefix()
    if not allowed:
        raise ValueError(
            f"refusing to read {location}: no workspace prefix is configured "
            f"({WORKSPACE_PREFIX_ENV} is unset), so this endpoint cannot tell "
            "whether the location is inside its own workspace."
        )
    if not location.startswith(allowed.rstrip("/") + "/"):
        raise ValueError(
            f"dataset location {location} is outside this capability's "
            "workspace; refusing to read it."
        )
    return location


def read_dataset(handle: dict | str) -> object:
    """Read a workspace dataset handle into a pandas DataFrame.

    Bound into the predictor module as a global (see :func:`bind_helpers`) so
    an agent-authored predictor can resolve the dataset reference it was handed
    without writing S3 plumbing. Two reasons it lives here rather than in the
    agent's code:

    * This image has no ``s3fs``/``fsspec``, so ``pd.read_parquet("s3://...")``
      cannot work — it would fail at serve time, after the deploy looked fine.
      We fetch the bytes over HTTP and parse them locally.
    * The location is request-supplied, so it must be checked against the
      workspace prefix. Routing every read through one function means the
      check cannot be forgotten.

    The bytes come from a presigned URL the caller attaches to the handle, not
    from this pod's own credentials: the predictor role grants no read on the
    workspace data prefix, so a handle with no URL is refused rather than
    attempted. That refusal is the point — it means an endpoint invoked around
    the capabilities server cannot read workspace data at all, instead of
    reading it with a boundary check that agent-authored code could skip by
    calling S3 itself.

    Args:
        handle: A ``WorkspaceObject`` dict (``{"location": "s3://...",
            "url": "https://..."}``). A bare location string still validates
            but carries no URL, so it cannot be read.

    Returns:
        The parsed DataFrame. ``.parquet`` and ``.csv`` are recognised;
        anything else is read as parquet, which is the platform default.

    Raises:
        ValueError: If the handle carries no location, the location is not an
            ``s3://`` URI inside this capability's workspace, the handle carries
            no presigned URL, or that URL addresses some object other than the
            location just validated.
    """
    # pandas is the one import worth deferring: it is the heaviest dependency in
    # this image, and a compute-only predictor that never reads a dataset should
    # not pay its import cost on every cold start.
    import pandas as pd  # noqa: PLC0415

    location = handle.get("location") if isinstance(handle, dict) else handle
    if not location:
        raise ValueError(
            f"dataset handle carries no 'location': {handle!r}. Pass the handle "
            "a data tool returned, not a bare dataset id."
        )
    validate_data_location(str(location))

    url = handle.get(DATASET_URL_KEY) if isinstance(handle, dict) else None
    if not url:
        raise ValueError(
            f"dataset handle for {location} carries no {DATASET_URL_KEY!r}. "
            "This endpoint holds no read permission on workspace data — the "
            "caller grants it per request by presigning the location it "
            "validated. Invoke the capability through its MCP tool rather than "
            "posting to the predictor directly."
        )

    parsed = urllib.parse.urlparse(str(location))
    body = _fetch_dataset_bytes(str(url), str(location))
    if parsed.path.endswith(".csv"):
        return pd.read_csv(io.BytesIO(body))
    return pd.read_parquet(io.BytesIO(body))


def bind_helpers(module: types.ModuleType) -> None:
    """Attach platform helpers to the predictor module as globals.

    Only fills names the predictor did not define itself: the agent's own
    ``read_dataset`` (or any same-named function) wins, since silently
    replacing a function it wrote and tested would be worse than letting it
    run. The module has already executed by the time this is called, so
    ``hasattr`` sees whatever it defined.
    """
    if not hasattr(module, "read_dataset"):
        module.read_dataset = read_dataset  # type: ignore[attr-defined]


def _guard_instance(instance: object) -> None:
    """Validate any dataset reference in one request instance.

    Enforced here rather than left to the agent-authored ``predict`` — a
    predictor that forgot to call :func:`validate_data_location` would be an
    unscoped reader of everything the pod's credentials reach. Recognises the
    ``WorkspaceObject`` shape the SDK hands out (``{"location": "s3://..."}``),
    nested under any key, which is the same contract ``ml.train(dataset=...)``
    takes.
    """
    if not isinstance(instance, dict):
        return
    for value in instance.values():
        if isinstance(value, dict) and "location" in value:
            validate_data_location(value["location"])


async def _predict_instances(predict_fn: Callable[[Any], Any], payload: dict) -> dict:
    """Run ``predict_fn`` over the payload's instances, off the event loop.

    The callable is arbitrary agent-authored *sync* code, and for a
    model-backed capability it is not cheap: a dataset-reference predictor
    calls :func:`read_dataset`, which fetches the object from S3 and decodes
    the parquet inline, and a batch payload multiplies that by the instance
    count. Called directly from an ``async def``, all of that would run on
    KServe's event loop — the same loop serving the readiness and liveness
    probes — so a slow read stalls the probes and gets a healthy pod restarted
    mid-request. :data:`_DATASET_READ_TIMEOUT_S` bounds how long that can last;
    ``asyncio.to_thread`` is what stops it happening at all.

    Two deliberate non-choices:

    * The guard runs first, on the loop, for every instance: it is a pure
      string check, and validating the whole batch up front means a payload
      with one out-of-workspace location does no work at all.
    * Instances are offloaded one at a time rather than gathered. It leaves a
      batch as sequential as it was before, but the predict callable and the
      model it closes over are agent-authored and nothing declares them
      thread-safe, so running them concurrently is not ours to assume. The
      loop is free either way, which is the part that mattered.
    """
    instances = payload.get("instances", [payload])
    for instance in instances:
        _guard_instance(instance)
    results = [await asyncio.to_thread(predict_fn, instance) for instance in instances]
    if (
        len(results) == 1
        and isinstance(results[0], dict)
        and "predictions" in results[0]
    ):
        return results[0]
    return {"predictions": results}


class FunctionPredictor(kserve.Model):
    """Wraps a bare predict() function."""

    def __init__(self, name: str, predict_fn):
        super().__init__(name)
        self._predict_fn = predict_fn
        self.ready = True

    async def predict(self, payload: dict, headers: dict | None = None) -> dict:
        # ``async def`` on purpose — kserve dispatches on
        # ``inspect.iscoroutinefunction(self.predict)`` and awaits it, which is
        # what lets the blocking work reach a worker thread.
        return await _predict_instances(self._predict_fn, payload)


class ClassPredictor(kserve.Model):
    """Wraps a class instance with a predict() method."""

    def __init__(self, name: str, instance):
        super().__init__(name)
        self._instance = instance
        self.ready = True

    async def predict(self, payload: dict, headers: dict | None = None) -> dict:
        return await _predict_instances(self._instance.predict, payload)


def build_model(module: types.ModuleType, model_name: str) -> kserve.Model:
    """Introspect module and wrap in appropriate kserve.Model."""
    if hasattr(module, "predict") and callable(module.predict):
        return FunctionPredictor(model_name, module.predict)

    for attr_name in dir(module):
        attr = getattr(module, attr_name)
        if (
            isinstance(attr, type)
            and hasattr(attr, "predict")
            and inspect.getmodule(attr) is module
        ):
            instance = attr()
            return ClassPredictor(model_name, instance)

    raise InferenceError(
        "Predictor source must define a top-level predict() function "
        "or a class with a predict() method."
    )
