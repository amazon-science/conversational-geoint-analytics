"""KServe predictor entry point.

Loads a Python source file from STORAGE_URI, introspects for a ``predict``
function or a class with a ``predict`` method, wraps it in a kserve.Model,
and starts the model server.

When FANGORN_MODEL_URI is set (a model-backed compute deployment), the trained
artifact is loaded and bound to the module as ``model`` BEFORE introspection,
so a class-based predictor can read it at construction time. ``read_dataset``
is bound the same way, so a predictor handed a dataset reference can resolve it
without S3 plumbing (this image has no s3fs).
"""

import os

import kserve

from .harness import (
    MODEL_URI_ENV,
    bind_helpers,
    bind_model,
    build_model,
    load_model_artifact,
    load_module,
    resolve_source,
)


def main():
    storage_uri = os.environ.get("STORAGE_URI", "")
    model_name = os.environ.get("MODEL_NAME", "model")
    model_uri = os.environ.get(MODEL_URI_ENV, "")

    if not storage_uri:
        raise RuntimeError("STORAGE_URI environment variable is required")

    source_path = resolve_source(storage_uri)
    module = load_module(source_path)

    # Platform helpers (dataset reading) before introspection, same reason as
    # the model bind below.
    bind_helpers(module)

    if model_uri:
        # Bind before build_model: ClassPredictor instantiates the predictor
        # class during introspection, and that constructor may read ``model``.
        bind_model(module, load_model_artifact(model_uri))

    model = build_model(module, model_name)

    kserve.ModelServer().start([model])


if __name__ == "__main__":
    main()
