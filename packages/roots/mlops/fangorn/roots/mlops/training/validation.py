"""Validation utilities for the MLOps server.

Functions here have no dependency on app state or configuration,
making them importable in test contexts without env vars.
"""

from __future__ import annotations

import ast
import re

#: What the compute runtime bundles, for the error messages. The domain science
#: libraries are named by convention, not listed: the predictor image installs
#: every one (a test checks it), so the capability builder names no domain.
_BUNDLED = (
    "numpy/scipy/pandas/scikit-learn/h3/pyarrow, plus the domain science "
    "libraries (fangorn.roots.<domain>.science) and the shapely/geopandas they need"
)

#: The only first-party packages the compute runtime has.
_SCIENCE_LIBRARY = re.compile(r"^fangorn\.roots\.[a-z_]+\.science(\.|$)")

# Heavy libraries the lightweight compute predictor image deliberately does NOT
# bundle (see _BUNDLED). A
# compute predictor that imports one of these crashes on startup — most often
# an agent trying to load a trained model from inside a stateless predictor
# (`import mlflow` / `import xgboost`). Catch it at deploy with an actionable
# message instead of letting the endpoint CrashLoopBackOff invisibly. The
# correct path for a trained model is ml.deploy(model_uri=...), which serves
# it on KServe's framework runtime (and can carry preprocessing if the logged
# artifact is a Pipeline / pyfunc).
_UNAVAILABLE_COMPUTE_IMPORTS: dict[str, str] = {
    "mlflow": "load a trained model",
    "xgboost": "use an XGBoost model",
    "lightgbm": "use a LightGBM model",
    "torch": "use a PyTorch model",
    "tensorflow": "use a TensorFlow model",
    "keras": "use a Keras model",
}


def _top_level_module(name: str) -> str:
    return name.split(".", 1)[0]


def validate_predict_symbol(code: str) -> str | None:
    """Check that code defines a predict() function or class with predict method,
    and that it imports nothing the compute runtime can't provide.

    Returns None on success, error message on failure.
    """
    _FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)

    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"Syntax error in predictor code: {e}"

    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module]
        for name in names:
            mod = _top_level_module(name)
            if mod == "fangorn" and not _SCIENCE_LIBRARY.match(name):
                return (
                    f"Compute predictor imports {name!r}, which the stateless "
                    f"compute runtime does not provide: of Fangorn's own packages "
                    f"it has only the domain science libraries "
                    f"(fangorn.roots.<domain>.science). It bundles {_BUNDLED}."
                )
            if mod in _UNAVAILABLE_COMPUTE_IMPORTS:
                reason = _UNAVAILABLE_COMPUTE_IMPORTS[mod]
                return (
                    f"Compute predictor imports {mod!r}, which the stateless "
                    f"compute runtime does not provide (it bundles {_BUNDLED}). "
                    f"It looks "
                    f"like this predictor is trying to {reason}: deploy the "
                    f"trained model with ml.deploy(model_uri=...) instead, which "
                    f"serves it on the framework runtime. If the model needs "
                    f"preprocessing at inference, bake it into the logged "
                    f"artifact (sklearn Pipeline or mlflow.pyfunc) at train time."
                )

    for node in ast.iter_child_nodes(tree):
        if isinstance(node, _FUNC_TYPES) and node.name == "predict":
            return None
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, _FUNC_TYPES) and item.name == "predict":
                    return None

    return (
        "Predictor code must define a top-level predict() function "
        "or a class with a predict() method."
    )
