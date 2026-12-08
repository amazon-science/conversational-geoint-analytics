"""Unit tests for the predictor entry point's WIRING ORDER.

``test_harness.py`` covers every piece in isolation — ``bind_model`` against a
hand-built module, ``bind_helpers`` called directly, ``load_model_artifact``
with the download stubbed out. What none of them covers is the composition, and
the composition is where the constraint lives:

    bind_helpers(module)  and  bind_model(module, ...)  must both run BEFORE
    build_model(module, name)

because :class:`ClassPredictor` instantiates the predictor class during
introspection and that constructor may read ``model``. Nothing imported
``fangorn.roots.mlops.predictor.__main__`` at all, so hoisting ``build_model`` above the binds
— or dropping ``bind_helpers`` outright — passed the whole unit suite and failed
only on a live cluster, with a class-based predictor, as an ``AttributeError``
on a pod that had already reported READY.
"""

from __future__ import annotations

import types

import pytest

from fangorn.roots.mlops.predictor import __main__ as entry
from fangorn.roots.mlops.predictor.harness import MODEL_URI_ENV


class _RecordingServer:
    """Stands in for ``kserve.ModelServer`` so ``main()`` returns."""

    started: list[list] = []

    def start(self, models: list) -> None:
        type(self).started.append(models)


@pytest.fixture
def wired(monkeypatch):
    """Run ``main()`` against stubs and report what ``build_model`` saw.

    The assertion target is deliberately the state of the module AT
    ``build_model`` call time, not afterwards: a reordered ``main()`` still ends
    with everything bound, so only the snapshot distinguishes correct wiring
    from broken wiring.
    """
    seen: dict = {}
    module = types.ModuleType("predictor_module")

    monkeypatch.setenv("STORAGE_URI", "/mnt/models")
    monkeypatch.setenv("MODEL_NAME", "endpoint-1")
    monkeypatch.setattr(entry, "resolve_source", lambda uri: "/mnt/models/predictor.py")
    monkeypatch.setattr(entry, "load_module", lambda path: module)
    monkeypatch.setattr(entry, "load_model_artifact", lambda uri: f"model:{uri}")
    monkeypatch.setattr(entry.kserve, "ModelServer", _RecordingServer)

    def fake_build_model(mod, name):
        seen["has_model"] = hasattr(mod, "model")
        seen["model"] = getattr(mod, "model", None)
        seen["has_read_dataset"] = hasattr(mod, "read_dataset")
        seen["model_name"] = name
        return f"built:{name}"

    monkeypatch.setattr(entry, "build_model", fake_build_model)
    _RecordingServer.started = []
    return seen, module


class TestModelBackedWiring:
    def test_model_and_helpers_are_bound_before_introspection(self, monkeypatch, wired):
        seen, _ = wired
        monkeypatch.setenv(MODEL_URI_ENV, "s3://bucket/artifacts")

        entry.main()

        assert seen["has_model"] is True, (
            "build_model ran before the model was bound — a class-based "
            "predictor reading ``model`` in its constructor would raise "
            "AttributeError on the first request to a READY pod."
        )
        assert seen["model"] == "model:s3://bucket/artifacts"
        assert seen["has_read_dataset"] is True, (
            "build_model ran before bind_helpers — a predictor calling "
            "read_dataset() would raise NameError at request time."
        )

    def test_the_built_model_is_what_gets_served(self, monkeypatch, wired):
        seen, _ = wired
        monkeypatch.setenv(MODEL_URI_ENV, "s3://bucket/artifacts")

        entry.main()

        assert seen["model_name"] == "endpoint-1"
        assert _RecordingServer.started == [["built:endpoint-1"]]


class TestStatelessComputeWiring:
    def test_no_model_is_bound_without_a_model_uri(self, monkeypatch, wired):
        """The stateless-compute path: source only, no artifact load."""
        seen, module = wired
        monkeypatch.delenv(MODEL_URI_ENV, raising=False)
        monkeypatch.setattr(
            entry,
            "load_model_artifact",
            lambda uri: pytest.fail("loaded an artifact without a model_uri"),
        )

        entry.main()

        assert seen["has_model"] is False
        assert not hasattr(module, "model")

    def test_helpers_are_bound_even_without_a_model(self, monkeypatch, wired):
        """``read_dataset`` is not model-backed — a compute predictor can take a
        dataset reference too."""
        seen, _ = wired
        monkeypatch.delenv(MODEL_URI_ENV, raising=False)

        entry.main()

        assert seen["has_read_dataset"] is True


class TestRequiredEnvironment:
    def test_missing_storage_uri_fails_fast(self, monkeypatch, wired):
        monkeypatch.delenv("STORAGE_URI", raising=False)
        monkeypatch.delenv(MODEL_URI_ENV, raising=False)
        with pytest.raises(RuntimeError, match="STORAGE_URI"):
            entry.main()
        assert _RecordingServer.started == []
