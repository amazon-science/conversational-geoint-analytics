"""Model-backed predictor: converts a Fahrenheit reading before calling the model.

The model was trained on Celsius ``temperature``. ``model`` is bound by the
harness before the endpoint serves traffic.
"""

# ruff: noqa: F821 -- `model` is injected by the harness.

import pandas as pd


def predict(payload):
    row = {**payload, "temperature": (payload["temperature_f"] - 32) * 5 / 9}
    frame = pd.DataFrame([row], columns=list(model.feature_names_in_))
    return {"predictions": [str(label) for label in model.predict(frame)]}
