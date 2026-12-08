"""Model-type breadth contract for the training image.

The automl guidance promises the agent it can build tabular models (sklearn /
xgboost), light neural nets (sklearn MLP), CV models (PIL + sklearn features —
no torch/cv2), and non-model stateless-compute capabilities (FFT, covariance /
Mahalanobis anomaly scoring). These tests exercise EACH recipe with the exact
library set installed in the training image (fangorn-python:dev): sklearn,
xgboost, scipy, numpy, pandas, PIL, mlflow — and crucially NOT
torch/lightgbm/tensorflow/cv2.

If a dependency is dropped from the image, or the guidance points at a library
that isn't there, the corresponding recipe fails here — before a 10-minute
live K8s round trip. Trained models also round-trip through
mlflow.save_model/load_model, the same serialize+reload path KServe uses.
"""

from __future__ import annotations

import tempfile
from io import BytesIO

import mlflow
import numpy as np
import pandas as pd
import pytest
from sklearn.datasets import make_classification
from sklearn.metrics import accuracy_score
from sklearn.model_selection import train_test_split

SEED = 42


@pytest.fixture()
def tabular():
    """A reproducible 3-class tabular dataset + a deterministic split."""
    X, y = make_classification(
        n_samples=400,
        n_features=8,
        n_informative=5,
        n_classes=3,
        n_clusters_per_class=1,
        weights=[0.5, 0.3, 0.2],
        random_state=SEED,
    )
    df = pd.DataFrame(X, columns=[f"f{i}" for i in range(X.shape[1])])
    y = pd.Series(y, name="target")
    return train_test_split(df, y, test_size=0.2, random_state=SEED, stratify=y)


def _roundtrip_sklearn(model, X_test):
    """save_model -> load_model -> predict, mirroring the Job + KServe path."""
    with tempfile.TemporaryDirectory() as d:
        mlflow.sklearn.save_model(
            model,
            d,
            serialization_format=mlflow.sklearn.SERIALIZATION_FORMAT_CLOUDPICKLE,
        )
        return mlflow.sklearn.load_model(d).predict(X_test)


class TestTrainedModelBreadth:
    """Each trained-model flavour fits, serializes via mlflow, reloads, scores."""

    def test_tabular_random_forest(self, tabular):
        from sklearn.ensemble import RandomForestClassifier

        Xtr, Xte, ytr, yte = tabular
        m = RandomForestClassifier(n_estimators=120, random_state=SEED).fit(Xtr, ytr)
        acc = accuracy_score(yte, _roundtrip_sklearn(m, Xte))
        assert acc > 0.6

    def test_tabular_xgboost(self, tabular):
        import xgboost as xgb

        Xtr, Xte, ytr, yte = tabular
        m = xgb.XGBClassifier(
            n_estimators=120, max_depth=4, random_state=SEED, eval_metric="mlogloss"
        ).fit(Xtr, ytr)
        with tempfile.TemporaryDirectory() as d:
            mlflow.xgboost.save_model(m, d)
            pred = mlflow.xgboost.load_model(d).predict(Xte)
        assert accuracy_score(yte, pred) > 0.6

    def test_light_neural_net_sklearn_mlp(self, tabular):
        """'Light neural net' is sklearn MLP — the image has no torch/keras."""
        from sklearn.neural_network import MLPClassifier
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler

        Xtr, Xte, ytr, yte = tabular
        m = make_pipeline(
            StandardScaler(),
            MLPClassifier(
                hidden_layer_sizes=(32, 16), max_iter=2000, random_state=SEED
            ),
        ).fit(Xtr, ytr)
        assert accuracy_score(yte, _roundtrip_sklearn(m, Xte)) > 0.6

    def test_cv_image_features_pil_sklearn(self):
        """CV without torch/cv2: PIL decode + numpy/sklearn texture features."""
        from PIL import Image
        from sklearn.ensemble import RandomForestClassifier

        rng = np.random.default_rng(SEED)

        def _img(kind: int) -> bytes:
            base = rng.integers(0, 60, size=(32, 32), dtype=np.uint8)
            if kind == 1:
                base[:, ::4] = 220  # vertical stripes
            else:
                base[::4, :] = 220  # horizontal stripes
            buf = BytesIO()
            Image.fromarray(base, mode="L").save(buf, format="PNG")
            return buf.getvalue()

        def _features(png: bytes) -> np.ndarray:
            arr = np.asarray(Image.open(BytesIO(png)).convert("L"), dtype=np.float64)
            hist, _ = np.histogram(arr, bins=8, range=(0, 255), density=True)
            return np.concatenate([
                hist,
                [
                    np.abs(np.diff(arr, axis=1)).mean(),
                    np.abs(np.diff(arr, axis=0)).mean(),
                ],
            ])

        X = np.array([_features(_img(i % 2)) for i in range(200)])
        y = np.array([i % 2 for i in range(200)])
        Xtr, Xte, ytr, yte = train_test_split(
            X, y, test_size=0.2, random_state=SEED, stratify=y
        )
        m = RandomForestClassifier(n_estimators=100, random_state=SEED).fit(Xtr, ytr)
        assert accuracy_score(yte, _roundtrip_sklearn(m, Xte)) > 0.8


class TestNonModelBreadth:
    """Stateless-compute capabilities: a predict() over numpy/scipy, no train."""

    def test_fft_spectral_feature(self):
        from scipy.fft import rfft

        def predict(payload: dict) -> dict:
            spectrum = np.abs(rfft(np.asarray(payload["samples"], dtype=np.float64)))
            peak = int(np.argmax(spectrum[1:]) + 1)
            return {"dominant_bin": peak, "peak_magnitude": float(spectrum[peak])}

        t = np.linspace(0, 1, 256, endpoint=False)
        sig = np.sin(2 * np.pi * 12 * t) + 0.3 * np.random.default_rng(
            SEED
        ).standard_normal(256)
        out = predict({"samples": sig.tolist()})
        assert 10 <= out["dominant_bin"] <= 14  # injected 12 Hz

    def test_mahalanobis_anomaly_scorer(self):
        """Constants fit from data; predict() is a stateless distance score."""
        rng = np.random.default_rng(SEED)
        normal = rng.multivariate_normal([0, 0, 0], np.eye(3) * [1, 2, 0.5], size=400)
        mu = normal.mean(axis=0)
        cov_inv = np.linalg.inv(np.cov(normal, rowvar=False))

        def predict(payload: dict) -> dict:
            x = np.asarray(payload["features"], dtype=np.float64) - mu
            d2 = float(x @ cov_inv @ x)
            return {"mahalanobis_sq": d2, "is_anomaly": d2 > 16.0}

        assert not predict({"features": [0.1, -0.2, 0.05]})["is_anomaly"]
        assert predict({"features": [8.0, 8.0, 8.0]})["is_anomaly"]


class TestTrainingImageLibraryContract:
    """Pin the install set the automl guidance promises — both presence and
    deliberate absence. A drift here means the guidance and image disagree."""

    def test_required_libraries_present(self):
        import importlib.util as u

        for mod in ["sklearn", "xgboost", "scipy", "numpy", "pandas", "PIL", "mlflow"]:
            assert u.find_spec(mod) is not None, f"{mod} missing from environment"

    def test_unavailable_libraries_absent(self):
        import importlib.util as u

        # The model-building guidance tells agents these are NOT installed. If
        # one shows up the guidance is stale (or the image grew a dep) — update
        # it rather than silently letting agents pick the library.
        for mod in ["torch", "tensorflow", "lightgbm", "cv2"]:
            assert u.find_spec(mod) is None, (
                f"{mod} is now installed — update the model-building skill's "
                f"available-libraries list to match."
            )

    def test_science_api_matches_skill(self):
        """Every fangorn.roots.geospatial.science name the model-building skill cites is importable.

        The skill tells agents to import specific helpers. If one is renamed or
        moved, the guidance sends agents at a function that no longer exists and
        they burn cells discovering it.

        The list is *parsed out of the skill file* rather than restated here. A
        hand-copied list is a second copy of the same information and drifts from
        the playbook it is meant to protect. Cite a name in the skill and it is
        covered automatically.

        fangorn.roots.geospatial.science ships in the training and predictor
        images but isn't a dependency of this test env, so skip when absent.
        """
        import importlib
        import importlib.util as u
        import re
        from pathlib import Path

        if u.find_spec("fangorn.roots.geospatial.science") is None:
            pytest.skip(
                "fangorn.roots.geospatial.science not installed in this env (cluster-only)"
            )

        skill = (
            Path(__file__).resolve().parents[5]
            / "src/entmoot/fangorn/entmoot/skills/model-building/SKILL.md"
        )
        # Deliberately NOT a skip: the whole point is to catch the skill's cited
        # names drifting, so a missing file is a broken test, not "nothing to do".
        assert skill.is_file(), f"model-building skill not found at {skill}"

        # ``from fangorn.roots.geospatial.science[.sub] import a, b`` and the parenthesised form.
        # The bare form stops at the first non-identifier, so prose following an
        # inline example is not mistaken for a name.
        idents = r"[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*"
        pattern = re.compile(
            rf"from\s+(fangorn.roots.geospatial.science(?:\.[\w.]+)?)\s+import\s+"
            rf"(?:\(([^)]*)\)|({idents}))"
        )

        cited: dict[str, set[str]] = {}
        for match in pattern.finditer(skill.read_text()):
            for name in (match.group(2) or match.group(3) or "").split(","):
                name = name.strip()
                if name.isidentifier():
                    cited.setdefault(match.group(1), set()).add(name)

        assert cited, (
            f"no fangorn.roots.geospatial.science imports parsed from {skill} — parser broke"
        )

        for module_name, names in sorted(cited.items()):
            module = importlib.import_module(module_name)
            missing = sorted(n for n in names if not hasattr(module, n))
            assert not missing, (
                f"{module_name} names cited in the model-building skill are "
                f"missing: "
                f"{missing}. Update the skill or restore the API."
            )

        # The skill also tells agents to call catalog() when an import fails, so
        # every cited name must be discoverable that way — otherwise following the
        # skill's own advice returns nothing.
        fs = importlib.import_module("fangorn.roots.geospatial.science")
        described = {name for names in fs.catalog().values() for name in names}
        undiscoverable = sorted(
            cited.get("fangorn.roots.geospatial.science", set()) - described
        )
        assert not undiscoverable, (
            f"cited but absent from catalog(): {undiscoverable}. Export them from "
            f"their subject module so catalog() describes them."
        )
