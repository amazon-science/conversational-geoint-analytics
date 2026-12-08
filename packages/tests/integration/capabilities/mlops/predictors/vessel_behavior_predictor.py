"""Model-backed compute predictor: feature engineering bundled with the model.

Deployed with ``ml.deploy(code=..., model_uri=...)``. The platform binds two
globals into this module before it serves traffic, which is why ``model`` and
``read_dataset`` are used here without being defined or imported:

* ``model`` — the trained sklearn Pipeline, unpickled from the MLflow artifact.
* ``read_dataset`` — reads a workspace dataset handle into a DataFrame. The
  serving image has no s3fs, so ``pd.read_parquet("s3://...")`` cannot work.

``engineer_features`` is byte-identical to the training script's copy
(``test_deploy_model_backed.py``): that is the whole point of this deployment
shape — the derivation that produced the training columns runs at serve time
too, so the caller passes raw rows and never has to reproduce it.
"""

# ruff: noqa: F821 -- `model` and `read_dataset` are injected by the harness.


def engineer_features(df):
    """Aggregate raw per-ping rows into one feature row per track."""
    return df.groupby("track_id").agg(
        speed_mean=("speed", "mean"),
        speed_std=("speed", "std"),
        heading_std=("heading", "std"),
    )


def predict(payload):
    raw = read_dataset(payload["dataset"])
    features = engineer_features(raw)
    return {
        "predictions": model.predict(features).tolist(),
        "track_ids": [str(t) for t in features.index],
    }
