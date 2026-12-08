"""Guards on the predictor image's dependency pins.

The predictor image serves models that were pickled somewhere else — by a SEADS
training Job running the `fangorn-python` image. Nothing at request time
re-validates that pairing, so a drift between the two images surfaces as a
runtime failure on a deployed, READY-looking endpoint. Two drifts have already
happened:

*   `fangorn.roots.geospatial.science` raised its `numpy` floor, and the Dockerfile's second
    (unconstrained) install silently upgraded numpy past the pandas/pyarrow
    wheels installed from `requirements.txt` — the image could not
    ``import pandas`` at all.
*   The predictor image sat on python 3.12 while training moved to 3.13.
    cloudpickle embeds any class defined in the training script BY VALUE, as
    raw code objects whose format is CPython-minor-version specific. Loading
    one under the wrong minor version does not raise — it segfaults when the
    method is called, i.e. on the first request.
*   kserve leaves its model server stack (FastAPI, the OpenTelemetry API)
    unpinned, so the image took PyPI's latest on every build. When
    opentelemetry-api 1.46.0 changed ``_logs.get_logger``'s signature, FastAPI's
    built-in telemetry raised a TypeError on every request: each endpoint built
    from then on answered every predict with HTTP 500, pod healthy.

None is visible to any other test: the image is only exercised by the
integration suite, which needs a cluster. These assertions are static, so they
run in unit CI on every change.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[5]
PREDICTOR_DIR = REPO_ROOT / "packages/infrastructure/docker/predictor"
DOCKERFILE = PREDICTOR_DIR / "Dockerfile"
REQUIREMENTS = PREDICTOR_DIR / "requirements.txt"
TRAINING_DOCKERFILE = REPO_ROOT / "packages/infrastructure/docker/python/Dockerfile"
LOCKFILE = REPO_ROOT / "uv.lock"

_PYTHON_TAG = re.compile(
    r"^FROM\s+(?:\S*python|\$\{PYTHON_IMAGE\}):(\d+\.\d+)-slim", re.MULTILINE
)
_PIN = re.compile(r"^([A-Za-z0-9_.\-]+)==([^\s;]+)", re.MULTILINE)

pytestmark = pytest.mark.skipif(
    not LOCKFILE.is_file(),
    reason="not a monorepo checkout — no uv.lock to compare pins against",
)


#: Libraries in every request's path through kserve's model server. kserve
#: does not pin them, so an unpinned one floats to PyPI's latest per build.
SERVING_STACK = ("fastapi", "opentelemetry-api")


def _python_minors(dockerfile: Path) -> set[str]:
    return set(_PYTHON_TAG.findall(dockerfile.read_text()))


def _pinned_requirements() -> dict[str, str]:
    """Pinned distributions from requirements.txt, keyed by normalised name."""
    return {
        name.lower().replace("_", "-"): version
        for name, version in _PIN.findall(REQUIREMENTS.read_text())
    }


def _locked_versions() -> dict[str, str]:
    with LOCKFILE.open("rb") as fh:
        lock = tomllib.load(fh)
    return {
        pkg["name"].lower().replace("_", "-"): pkg["version"]
        for pkg in lock.get("package", [])
        if "version" in pkg
    }


class TestPythonVersionMatchesTraining:
    def test_predictor_and_training_images_share_a_python_minor(self):
        """A mismatch segfaults cloudpickle-embedded training classes.

        Both files are checked for every ``python:X.Y-slim`` base they use, so a
        multi-stage build cannot sneak a second version in through a stage the
        final image inherits from.
        """
        predictor = _python_minors(DOCKERFILE)
        training = _python_minors(TRAINING_DOCKERFILE)
        assert predictor, f"no python:X.Y-slim base found in {DOCKERFILE}"
        assert training, f"no python:X.Y-slim base found in {TRAINING_DOCKERFILE}"
        assert predictor == training, (
            f"predictor image python {sorted(predictor)} != training image "
            f"python {sorted(training)}. cloudpickle serialises "
            "training-script-defined classes as version-specific code objects; "
            "loading them under a different CPython minor version segfaults at "
            "request time. Move both together."
        )


class TestRequirementsTrackTheLockfile:
    """Every pin in the image must be the version training actually resolves."""

    def test_pins_match_uv_lock(self):
        locked = _locked_versions()
        drifted = {
            name: (pinned, locked[name])
            for name, pinned in _pinned_requirements().items()
            if name in locked and pinned != locked[name]
        }
        assert not drifted, (
            "predictor requirements.txt has drifted from uv.lock "
            f"(pinned vs locked): {drifted}. The training Job pickles with the "
            "locked versions and this image unpickles with the pinned ones. "
            "Fix: `uv run python "
            "packages/infrastructure/scripts/sync-derived-versions.py` "
            "(Renovate runs it as a postUpgradeTask)."
        )

    @pytest.mark.parametrize("package", SERVING_STACK)
    def test_the_serving_stack_is_pinned(self, package):
        assert package in _pinned_requirements(), (
            f"{package} is unpinned in predictor requirements.txt, so every "
            "image build takes PyPI's latest. Pin it to uv.lock's version."
        )

    def test_every_pin_is_a_workspace_dependency(self):
        """A pin absent from uv.lock is unverifiable — it may already be a skew.

        Also catches a rename (``sklearn`` vs ``scikit-learn``) silently
        turning the check above into a no-op for that package.
        """
        locked = _locked_versions()
        unknown = sorted(set(_pinned_requirements()) - set(locked))
        assert not unknown, (
            f"predictor requirements.txt pins {unknown}, which the workspace "
            "does not resolve — the train/serve pairing cannot be checked. "
            "Add it to the workspace or drop the pin."
        )
