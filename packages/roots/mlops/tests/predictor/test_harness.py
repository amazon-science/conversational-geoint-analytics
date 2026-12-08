"""Unit tests for the predictor harness module."""

import asyncio
import io
import os
import pickle
import threading
import types

import pytest

from fangorn.roots.mlops.predictor import harness
from fangorn.roots.mlops.predictor.harness import (
    WORKSPACE_PREFIX_ENV,
    ClassPredictor,
    FunctionPredictor,
    bind_helpers,
    bind_model,
    load_model_artifact,
    read_dataset,
    validate_data_location,
)
from fangorn.roots.mlops.predictor.harness import (
    build_model as _build_model,
)


def _make_module_with_function(fn):
    mod = types.ModuleType("test_predictor")
    mod.predict = fn
    return mod


def _make_module_with_class(cls):
    import sys

    mod = types.ModuleType("test_predictor")
    sys.modules["test_predictor"] = mod
    cls.__module__ = "test_predictor"
    setattr(mod, cls.__name__, cls)
    return mod


class TestFunctionPredictor:
    async def test_wraps_function_and_returns_predictions(self):
        def predict(payload):
            return {"result": payload["x"] * 2}

        model = FunctionPredictor("test", predict)
        result = await model.predict({"instances": [{"x": 5}]})
        assert result == {"predictions": [{"result": 10}]}

    async def test_single_instance_with_predictions_key_passthrough(self):
        def predict(payload):
            return {"predictions": [42]}

        model = FunctionPredictor("test", predict)
        result = await model.predict({"instances": [{"x": 1}]})
        assert result == {"predictions": [42]}

    async def test_multiple_instances(self):
        def predict(payload):
            return payload["x"] + 1

        model = FunctionPredictor("test", predict)
        result = await model.predict({"instances": [{"x": 1}, {"x": 2}, {"x": 3}]})
        assert result == {"predictions": [2, 3, 4]}


class TestClassPredictor:
    async def test_wraps_class_instance(self):
        class MyModel:
            def predict(self, payload):
                return {"score": payload.get("val", 0) * 10}

        instance = MyModel()
        model = ClassPredictor("test", instance)
        result = await model.predict({"instances": [{"val": 3}]})
        assert result == {"predictions": [{"score": 30}]}


class TestBuildModel:
    def test_finds_top_level_function(self):
        mod = _make_module_with_function(lambda p: p)
        model = _build_model(mod, "test")
        assert isinstance(model, FunctionPredictor)
        assert model.ready is True

    def test_finds_class_with_predict(self):
        class Scorer:
            def predict(self, payload):
                return payload

        mod = _make_module_with_class(Scorer)
        model = _build_model(mod, "test")
        assert isinstance(model, ClassPredictor)

    def test_raises_when_no_predict_found(self):
        mod = types.ModuleType("empty_module")
        mod.helper = lambda: None
        with pytest.raises(Exception, match="predict"):
            _build_model(mod, "test")


class _Doubler:
    """Stands in for a fitted estimator; pickles by reference (module-level)."""

    def predict(self, features):
        return [f * 2 for f in features]


def _write_artifact(dest_dir: str, mlmodel: str | None, filename: str) -> None:
    """Write a minimal MLflow artifact dir: optional MLmodel + a pickled model."""
    if mlmodel is not None:
        with open(os.path.join(dest_dir, "MLmodel"), "w") as fh:
            fh.write(mlmodel)
    model_path = os.path.join(dest_dir, filename)
    os.makedirs(os.path.dirname(model_path), exist_ok=True)
    with open(model_path, "wb") as fh:
        pickle.dump(_Doubler(), fh)


class TestLoadModelArtifact:
    """The mlflow-free artifact load that model-backed compute depends on."""

    def test_rejects_non_s3_uri(self):
        with pytest.raises(ValueError, match="s3://"):
            load_model_artifact("/mnt/models/model")

    def test_reads_pickled_model_filename_from_mlmodel(self, monkeypatch):
        # A real sklearn MLmodel nests the file under model/, so a hardcoded
        # model.pkl at the root would miss it.
        mlmodel = (
            "flavors:\n"
            "  python_function:\n"
            "    loader_module: mlflow.sklearn\n"
            "  sklearn:\n"
            "    pickled_model: model/estimator.pkl\n"
            "    serialization_format: cloudpickle\n"
        )
        monkeypatch.setattr(
            harness,
            "_download_prefix",
            lambda bucket, prefix, dest: _write_artifact(
                dest, mlmodel, "model/estimator.pkl"
            ),
        )
        model = load_model_artifact("s3://bucket/mlflow/1/models/m-abc/artifacts")
        assert model.predict([1, 2]) == [2, 4]

    def test_falls_back_to_model_pkl_without_mlmodel(self, monkeypatch):
        monkeypatch.setattr(
            harness,
            "_download_prefix",
            lambda bucket, prefix, dest: _write_artifact(dest, None, "model.pkl"),
        )
        model = load_model_artifact("s3://bucket/artifacts")
        assert model.predict([3]) == [6]

    def test_raises_when_artifact_has_no_pickled_model(self, monkeypatch):
        monkeypatch.setattr(
            harness,
            "_download_prefix",
            lambda bucket, prefix, dest: None,  # downloaded nothing usable
        )
        with pytest.raises(ValueError, match="No pickled model file"):
            load_model_artifact("s3://bucket/artifacts")


class TestBindModel:
    def test_binds_as_module_global(self):
        mod = types.ModuleType("test_predictor")
        bind_model(mod, _Doubler())
        assert mod.model.predict([2]) == [4]

    async def test_class_predictor_reads_bound_model(self):
        """A class-based predictor resolves ``model`` off its module globals.

        ClassPredictor instantiates with no arguments, so module-level
        binding is the only injection point that reaches it.
        """
        mod = types.ModuleType("test_predictor")
        bind_model(mod, _Doubler())

        class Scorer:
            def predict(self, payload):
                return {"out": mod.model.predict(payload["x"])}

        result = await ClassPredictor("test", Scorer()).predict({
            "instances": [{"x": [5]}]
        })
        assert result == {"predictions": [{"out": [10]}]}


class TestValidateDataLocation:
    PREFIX = "s3://bucket/fangorn/ws-1"

    def test_accepts_location_inside_workspace(self):
        loc = f"{self.PREFIX}/query/abc.parquet"
        assert validate_data_location(loc, prefix=self.PREFIX) == loc

    def test_rejects_location_outside_workspace(self):
        with pytest.raises(ValueError, match="outside this capability's workspace"):
            validate_data_location(
                "s3://bucket/fangorn/ws-2/query/abc.parquet", prefix=self.PREFIX
            )

    def test_rejects_sibling_prefix_that_shares_a_string_prefix(self):
        """``ws-10`` must not pass as being inside ``ws-1``."""
        with pytest.raises(ValueError, match="outside this capability's workspace"):
            validate_data_location(
                "s3://bucket/fangorn/ws-10/query/abc.parquet", prefix=self.PREFIX
            )

    def test_rejects_non_s3_scheme(self):
        with pytest.raises(ValueError, match="s3:// URI"):
            validate_data_location("/mnt/data.parquet", prefix=self.PREFIX)

    def test_refuses_every_location_when_no_prefix_configured(self, monkeypatch):
        """Fails CLOSED on an unconfigured boundary.

        This used to allow any ``s3://`` location. The pod holds workspace AWS
        credentials, so an unbounded read is strictly worse than a refused one
        — and the deploy tool omits the env var only when its own bucket is
        unset, which is a misconfiguration rather than a supported mode.
        """
        monkeypatch.delenv(WORKSPACE_PREFIX_ENV, raising=False)
        with pytest.raises(ValueError, match="no workspace prefix is configured"):
            validate_data_location("s3://bucket/anything.parquet")

    def test_reports_the_scheme_error_first(self, monkeypatch):
        """A local path gets the specific diagnostic even with no prefix set."""
        monkeypatch.delenv(WORKSPACE_PREFIX_ENV, raising=False)
        with pytest.raises(ValueError, match="s3:// URI"):
            validate_data_location("/mnt/data.parquet")


class TestRequestGuard:
    """The wrappers validate dataset refs so agent code cannot skip it."""

    async def test_predictor_refuses_out_of_workspace_dataset_ref(self, monkeypatch):
        monkeypatch.setenv(WORKSPACE_PREFIX_ENV, "s3://bucket/fangorn/ws-1")
        called = []

        def predict(payload):
            called.append(payload)
            return {"ok": True}

        model = FunctionPredictor("test", predict)
        payload = {
            "instances": [{"dataset": {"location": "s3://other/secret.parquet"}}]
        }
        with pytest.raises(ValueError, match="outside this capability's workspace"):
            await model.predict(payload)
        assert called == []  # refused before the predictor body ran

    async def test_predictor_rejects_a_batch_before_running_any_of_it(
        self, monkeypatch
    ):
        """One bad location refuses the WHOLE batch, doing no work.

        The guard loop runs to completion before the first offload, so a payload
        that smuggles an out-of-workspace reference behind a legitimate instance
        cannot get the legitimate one executed first.
        """
        monkeypatch.setenv(WORKSPACE_PREFIX_ENV, "s3://bucket/fangorn/ws-1")
        called = []

        def predict(payload):
            called.append(payload)
            return {"ok": True}

        model = FunctionPredictor("test", predict)
        payload = {
            "instances": [
                {"dataset": {"location": "s3://bucket/fangorn/ws-1/a.parquet"}},
                {"dataset": {"location": "s3://other/secret.parquet"}},
            ]
        }
        with pytest.raises(ValueError, match="outside this capability's workspace"):
            await model.predict(payload)
        assert called == []

    async def test_predictor_passes_in_workspace_dataset_ref(self, monkeypatch):
        monkeypatch.setenv(WORKSPACE_PREFIX_ENV, "s3://bucket/fangorn/ws-1")

        def predict(payload):
            return {"loc": payload["dataset"]["location"]}

        loc = "s3://bucket/fangorn/ws-1/query/a.parquet"
        model = FunctionPredictor("test", predict)
        result = await model.predict({"instances": [{"dataset": {"location": loc}}]})
        assert result == {"predictions": [{"loc": loc}]}


class TestPredictRunsOffTheEventLoop:
    """The predict callable must not execute on KServe's event loop.

    A model-backed predictor reads its dataset from S3 and decodes parquet
    inside ``predict``. Run inline on the loop, that stalls the readiness and
    liveness probes the same loop serves, and a healthy pod gets restarted
    mid-request — a failure that only appears under a real payload against a
    real endpoint, which is exactly where it is most expensive to find.
    """

    async def test_the_callable_runs_on_a_worker_thread(self):
        loop_thread = threading.get_ident()
        seen: dict = {}

        def predict(payload):
            seen["thread"] = threading.get_ident()
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                seen["on_loop"] = False
            else:
                seen["on_loop"] = True
            return {"ok": True}

        await FunctionPredictor("test", predict).predict({"instances": [{}]})

        assert seen["thread"] != loop_thread, "predict ran on the event loop's thread"
        assert seen["on_loop"] is False

    async def test_the_loop_keeps_serving_while_predict_blocks(self):
        """Non-vacuous: only a *scheduled* coroutine can unblock ``predict``.

        Run inline on the loop, ``probe`` never gets scheduled, the event is
        never set, and this deadlocks until the timeout — the same starvation
        the probes suffered.
        """
        release = threading.Event()
        served: list[str] = []

        def predict(payload):
            assert release.wait(timeout=5), "the loop never scheduled the probe"
            return {"ok": True}

        async def probe():
            served.append("ok")
            release.set()

        result, _ = await asyncio.wait_for(
            asyncio.gather(
                FunctionPredictor("test", predict).predict({"instances": [{}]}),
                probe(),
            ),
            timeout=10,
        )

        assert served == ["ok"]
        assert result == {"predictions": [{"ok": True}]}

    async def test_a_class_predictor_is_offloaded_too(self):
        """Both wrappers share ``_predict_instances``; assert it, don't assume."""
        loop_thread = threading.get_ident()
        seen: dict = {}

        class Scorer:
            def predict(self, payload):
                seen["thread"] = threading.get_ident()
                return {"ok": True}

        await ClassPredictor("test", Scorer()).predict({"instances": [{}]})

        assert seen["thread"] != loop_thread


class _StubFetch:
    """Records the URLs fetched and replays canned bytes.

    Takes the location too, because the fetch requires it: the real function
    refuses a URL that does not address the validated location, so a stub with
    the old one-argument signature would hide a caller that stopped passing it.
    """

    def __init__(self, body: bytes):
        self._body = body
        self.urls: list[str] = []
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, location: str) -> bytes:
        self.urls.append(url)
        self.calls.append((url, location))
        return self._body


def _stub_fetch(monkeypatch, body: bytes) -> _StubFetch:
    """Point the harness's presigned-URL fetch at canned bytes."""
    stub = _StubFetch(body)
    monkeypatch.setattr(harness, "_fetch_dataset_bytes", stub)
    return stub


class TestReadDataset:
    """The platform-provided dataset reader bound into agent predictors.

    Exists because the predictor image ships no s3fs, so an agent's
    ``pd.read_parquet("s3://...")`` would fail at serve time — after the
    deploy looked healthy.

    The read goes through a presigned URL the caller attaches, not this pod's
    credentials: the predictor role grants no access to the data prefix, so
    agent-authored code cannot bypass the workspace check by calling S3 itself.
    """

    PREFIX = "s3://bucket/fangorn/ws-1"
    URL = "https://bucket.s3.amazonaws.com/fangorn/ws-1/query/a.parquet?X-Amz-Sig=x"

    @staticmethod
    def _presigned(location: str) -> str:
        """A virtual-hosted presigned URL for ``location``, as botocore mints.

        Built from the location rather than written out, because the two are no
        longer independent: a hand-written URL that drifted from its location
        would be refused, and a test pairing them arbitrarily would describe a
        request the endpoint now rejects.
        """
        bucket, _, key = location.removeprefix("s3://").partition("/")
        return f"https://{bucket}.s3.us-west-2.amazonaws.com/{key}?X-Amz-Sig=x"

    @pytest.fixture
    def frame(self):
        import pandas as pd

        return pd.DataFrame({"track_id": ["a", "b"], "speed": [1.5, 2.5]})

    @pytest.fixture(autouse=True)
    def workspace(self, monkeypatch):
        monkeypatch.setenv(WORKSPACE_PREFIX_ENV, self.PREFIX)

    def test_reads_parquet_from_a_workspace_object_handle(self, monkeypatch, frame):
        buf = io.BytesIO()
        frame.to_parquet(buf)
        stub = _stub_fetch(monkeypatch, buf.getvalue())

        result = read_dataset({
            "location": f"{self.PREFIX}/query/a.parquet",
            "url": self.URL,
        })

        assert list(result.columns) == ["track_id", "speed"]
        assert len(result) == 2
        assert stub.urls == [self.URL]
        # The location travels with the url so the fetch can bind the two.
        assert stub.calls == [(self.URL, f"{self.PREFIX}/query/a.parquet")]

    def test_reads_csv_by_extension(self, monkeypatch, frame):
        """The EXTENSION decides the parser, and it comes off the location —
        a presigned URL carries query parameters that would defeat the check."""
        _stub_fetch(monkeypatch, frame.to_csv(index=False).encode())

        result = read_dataset({
            "location": f"{self.PREFIX}/upload/a.csv",
            "url": self._presigned(f"{self.PREFIX}/upload/a.csv"),
        })

        assert list(result.columns) == ["track_id", "speed"]

    def test_unknown_extension_is_read_as_parquet(self, monkeypatch, frame):
        """Parquet is the platform default for STRUCTURED objects."""
        buf = io.BytesIO()
        frame.to_parquet(buf)
        _stub_fetch(monkeypatch, buf.getvalue())

        result = read_dataset({
            "location": f"{self.PREFIX}/query/a",
            "url": self._presigned(f"{self.PREFIX}/query/a"),
        })

        assert len(result) == 2

    def test_refuses_a_handle_with_no_presigned_url(self, monkeypatch):
        """A validated location this pod cannot read is not a readable dataset.

        Reached when the endpoint is POSTed to directly instead of through its
        MCP tool — the case the harness-side workspace check exists for. The
        refusal is the boundary now: with no data-prefix grant on the role,
        there is nothing for unsigned code to fall back to.
        """
        stub = _stub_fetch(monkeypatch, b"")
        with pytest.raises(ValueError, match="carries no 'url'"):
            read_dataset({"location": f"{self.PREFIX}/query/a.parquet"})
        assert stub.urls == []

    def test_a_bare_location_string_cannot_be_read(self, monkeypatch):
        """It validates, but a string has nowhere to carry the grant."""
        stub = _stub_fetch(monkeypatch, b"")
        with pytest.raises(ValueError, match="carries no 'url'"):
            read_dataset(f"{self.PREFIX}/query/a.parquet")
        assert stub.urls == []

    def test_rejects_a_handle_without_a_location(self, monkeypatch):
        stub = _stub_fetch(monkeypatch, b"")
        with pytest.raises(ValueError, match="carries no 'location'"):
            read_dataset({"dataset_id": "abc"})
        assert stub.urls == []

    def test_refuses_a_location_outside_the_workspace(self, monkeypatch):
        """The second gate: this endpoint is reachable in-cluster directly.

        Checked BEFORE the url, so a caller cannot pair a foreign location with
        a URL it signed for something else and have the location go unread.
        """
        stub = _stub_fetch(monkeypatch, b"")
        with pytest.raises(ValueError, match="outside this capability's workspace"):
            read_dataset({"location": "s3://other/secret.parquet", "url": self.URL})
        assert stub.urls == []  # refused before any fetch

    def test_refuses_a_non_s3_location(self, monkeypatch):
        stub = _stub_fetch(monkeypatch, b"")
        with pytest.raises(ValueError, match="s3:// URI"):
            read_dataset({"location": "/mnt/data.parquet", "url": self.URL})
        assert stub.urls == []

    def test_refuses_a_url_that_points_somewhere_else(self, monkeypatch):
        """A location inside the workspace does not license fetching any host.

        Both fields come from the request body, so a direct in-cluster POST can
        pair a location that passes the workspace check with a URL of its own
        choosing. Reached end to end here — through the real fetch rather than
        the stub — because the refusal is the whole protection: it is what stops
        the pod being a request-triggered fetcher of arbitrary hosts, and stops
        a predictor scoring bytes the boundary check never approved.
        """
        opened: list[str] = []
        monkeypatch.setattr(
            harness.urllib.request,
            "urlopen",
            lambda url, timeout=None: opened.append(url),
        )

        with pytest.raises(ValueError, match="does not address"):
            read_dataset({
                "location": f"{self.PREFIX}/query/a.parquet",
                "url": "https://attacker.example/exfil?X-Amz-Sig=x",
            })

        assert opened == [], "fetched a url that did not address the location"


class TestUrlTargetsLocation:
    """The binding between a request's presigned url and its validated location.

    Without it, ``validate_data_location`` checks one field and the fetch uses
    another — so the location check constrains nothing that actually happens.
    """

    LOCATION = "s3://bucket/fangorn/ws-1/query/a.parquet"

    @pytest.mark.parametrize(
        "url",
        [
            "https://bucket.s3.amazonaws.com/fangorn/ws-1/query/a.parquet?X-Amz-Sig=x",
            "https://bucket.s3.us-west-2.amazonaws.com/fangorn/ws-1/query/a.parquet",
            "https://bucket.s3.dualstack.us-west-2.amazonaws.com/fangorn/ws-1/query/a.parquet",
            "https://bucket.s3-fips.us-west-2.amazonaws.com/fangorn/ws-1/query/a.parquet",
            # Path-style, which botocore emits for buckets it cannot address
            # virtual-hosted (a dotted name, most commonly).
            "https://s3.us-west-2.amazonaws.com/bucket/fangorn/ws-1/query/a.parquet",
        ],
    )
    def test_accepts_the_addressing_styles_botocore_emits(self, url):
        assert harness._url_targets_location(url, self.LOCATION)

    def test_accepts_a_percent_encoded_key(self):
        """botocore quotes the key into the path; an encoded-but-identical key
        addresses the same object and must not be refused."""
        location = "s3://bucket/fangorn/ws-1/query/a b.parquet"
        url = (
            "https://bucket.s3.us-west-2.amazonaws.com/fangorn/ws-1/query/a%20b.parquet"
        )
        assert harness._url_targets_location(url, location)

    @pytest.mark.parametrize(
        ("url", "why"),
        [
            (
                "https://attacker.example/fangorn/ws-1/query/a.parquet",
                "unrelated host",
            ),
            (
                "https://bucket.attacker.example/fangorn/ws-1/query/a.parquet",
                "host merely starts with the bucket name",
            ),
            (
                "https://bucket.s3.us-west-2.amazonaws.com.attacker.example/fangorn/ws-1/query/a.parquet",
                "amazonaws.com is a label, not the suffix",
            ),
            (
                "https://bucket.s3.us-west-2.amazonaws.com/fangorn/ws-2/query/a.parquet",
                "another workspace's key on the right host",
            ),
            (
                "https://bucket.s3.us-west-2.amazonaws.com/fangorn/ws-1/query/",
                "prefix of the key, not the key",
            ),
            (
                "https://s3.us-west-2.amazonaws.com/other/fangorn/ws-1/query/a.parquet",
                "path-style pointing at a different bucket",
            ),
        ],
    )
    def test_refuses_a_url_that_addresses_anything_else(self, url, why):
        assert not harness._url_targets_location(url, self.LOCATION), why

    @pytest.mark.parametrize(
        "location", ["s3://bucket", "s3://bucket/", "s3:///key", ""]
    )
    def test_a_location_naming_no_object_matches_nothing(self, location):
        """Fails closed: with no bucket-and-key to bind to, there is nothing a
        url could be checked against."""
        assert not harness._url_targets_location(
            "https://bucket.s3.us-west-2.amazonaws.com/key", location
        )


class TestFetchDatasetBytes:
    LOCATION = "s3://bucket/fangorn/ws-1/query/a.parquet"
    URL = "https://bucket.s3.us-west-2.amazonaws.com/fangorn/ws-1/query/a.parquet?sig=x"

    def test_refuses_a_non_https_url(self):
        """``urlopen`` also opens ``file://``, which would turn a
        request-supplied url into a local-file read primitive."""
        with pytest.raises(ValueError, match="https:// presigned URL"):
            harness._fetch_dataset_bytes("file:///etc/passwd", self.LOCATION)

    def test_checks_the_target_before_opening_anything(self, monkeypatch):
        """The guard is only worth having if it precedes the request."""
        opened: list[str] = []
        monkeypatch.setattr(
            harness.urllib.request,
            "urlopen",
            lambda url, timeout=None: opened.append(url),
        )

        with pytest.raises(ValueError, match="does not address"):
            harness._fetch_dataset_bytes("https://attacker.example/x", self.LOCATION)

        assert opened == []

    def test_carries_a_finite_timeout(self, monkeypatch):
        """The fetch runs on a worker thread; a silent peer would otherwise
        hold that thread, and the request, indefinitely."""
        seen: dict = {}

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"payload"

        def fake_urlopen(url, timeout=None):
            seen["url"] = url
            seen["timeout"] = timeout
            return _Response()

        monkeypatch.setattr(harness.urllib.request, "urlopen", fake_urlopen)

        assert harness._fetch_dataset_bytes(self.URL, self.LOCATION) == b"payload"
        assert seen["timeout"], "no timeout on the dataset fetch"

    def test_sends_no_credentials(self, monkeypatch):
        """The whole point of presigning: the pod has no data-prefix grant, so
        a fetch that reached for ambient credentials would just 403."""
        captured: dict = {}

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b""

        def fake_urlopen(url, timeout=None):
            captured["args"] = (url, timeout)
            return _Response()

        monkeypatch.setattr(harness.urllib.request, "urlopen", fake_urlopen)
        harness._fetch_dataset_bytes(self.URL, self.LOCATION)

        # A bare url string, not a Request carrying auth headers.
        assert captured["args"][0] == self.URL


class _StubPaginatingS3:
    """Stands in for the S3 client ``_download_prefix`` drives.

    Pages are returned exactly as handed in, so a test can assert that more
    than one page is consumed. ``download_file`` writes a byte, which is all
    ``_download_prefix`` needs to have "downloaded" something.
    """

    def __init__(self, pages: list[list[dict]]):
        self._pages = pages
        self.downloaded: list[tuple[str, str]] = []
        self.paginate_kwargs: dict = {}

    def get_paginator(self, operation: str):
        assert operation == "list_objects_v2"
        return self

    def paginate(self, **kwargs):
        # S3 matches ``Prefix`` as a plain string prefix, so filter likewise.
        self.paginate_kwargs = kwargs
        prefix = kwargs.get("Prefix", "")
        for page in self._pages:
            kept = [obj for obj in page if obj["Key"].startswith(prefix)]
            yield {"Contents": kept} if kept else {}

    def download_file(self, bucket: str, key: str, local_path: str):
        self.downloaded.append((key, local_path))
        with open(local_path, "wb") as fh:
            fh.write(b"x")


def _stub_paginating_boto3(monkeypatch, pages: list[list[dict]]) -> _StubPaginatingS3:
    stub = _StubPaginatingS3(pages)
    monkeypatch.setattr(harness.boto3, "client", lambda *a, **kw: stub)
    return stub


class TestDownloadPrefix:
    """The artifact download, exercised for real rather than monkeypatched away.

    ``TestLoadModelArtifact`` stubs ``_download_prefix`` out, so without this
    class none of its logic ran in unit CI — and it only executes inside the
    predictor pod, where a regression surfaces as a crash-looping endpoint
    minutes after a deploy that reported success.
    """

    def test_preserves_relative_paths_under_dest_dir(self, monkeypatch, tmp_path):
        """The key arithmetic is what keeps ``MLmodel`` next to
        ``model/estimator.pkl``, which ``_pickled_model_path`` then relies on."""
        stub = _stub_paginating_boto3(
            monkeypatch,
            [[{"Key": "p/MLmodel"}, {"Key": "p/model/estimator.pkl"}]],
        )
        dest = tmp_path / "artifact"
        dest.mkdir()

        harness._download_prefix("bucket", "p", str(dest))

        assert (dest / "MLmodel").is_file()
        assert (dest / "model" / "estimator.pkl").is_file()
        assert stub.paginate_kwargs == {"Bucket": "bucket", "Prefix": "p/"}

    def test_strips_a_leading_slash_off_the_relative_path(self, monkeypatch, tmp_path):
        """``load_model_artifact`` strips a trailing ``/`` off the prefix, so
        the remainder starts with one — an unstripped ``/model/estimator.pkl``
        is an ABSOLUTE path and would write outside dest_dir."""
        stub = _stub_paginating_boto3(monkeypatch, [[{"Key": "p/model/estimator.pkl"}]])
        dest = tmp_path / "artifact"
        dest.mkdir()

        harness._download_prefix("bucket", "p", str(dest))

        assert (dest / "model" / "estimator.pkl").is_file()
        assert all(local.startswith(str(dest)) for _, local in stub.downloaded), (
            stub.downloaded
        )

    def test_ignores_objects_under_a_sibling_prefix(self, monkeypatch, tmp_path):
        """``.../m-1`` must not pull in ``.../m-10/...`` — S3 prefixes are plain
        string prefixes, so the listing needs the trailing slash."""
        stub = _stub_paginating_boto3(
            monkeypatch,
            [[{"Key": "models/m-1/MLmodel"}, {"Key": "models/m-10/MLmodel"}]],
        )
        dest = tmp_path / "artifact"
        dest.mkdir()

        harness._download_prefix("bucket", "models/m-1", str(dest))

        assert [key for key, _ in stub.downloaded] == ["models/m-1/MLmodel"]

    def test_skips_pseudo_directory_keys(self, monkeypatch, tmp_path):
        stub = _stub_paginating_boto3(
            monkeypatch,
            [[{"Key": "p/"}, {"Key": "p/model/"}, {"Key": "p/MLmodel"}]],
        )
        dest = tmp_path / "artifact"
        dest.mkdir()

        harness._download_prefix("bucket", "p", str(dest))

        assert [key for key, _ in stub.downloaded] == ["p/MLmodel"]

    def test_consumes_every_page(self, monkeypatch, tmp_path):
        """A real MLflow artifact dir can exceed one page of results."""
        stub = _stub_paginating_boto3(
            monkeypatch,
            [[{"Key": "p/MLmodel"}], [{"Key": "p/model/estimator.pkl"}]],
        )
        dest = tmp_path / "artifact"
        dest.mkdir()

        harness._download_prefix("bucket", "p", str(dest))

        assert len(stub.downloaded) == 2
        assert (dest / "model" / "estimator.pkl").is_file()

    def test_raises_when_the_prefix_is_empty(self, monkeypatch, tmp_path):
        """The sole diagnostic for a wrong FANGORN_MODEL_URI."""
        _stub_paginating_boto3(monkeypatch, [[]])
        with pytest.raises(ValueError, match="No objects found under s3://bucket/p"):
            harness._download_prefix("bucket", "p", str(tmp_path))

    def test_raises_when_the_prefix_holds_only_directory_markers(
        self, monkeypatch, tmp_path
    ):
        """Skipped keys must not count as a successful download."""
        _stub_paginating_boto3(monkeypatch, [[{"Key": "p/"}]])
        with pytest.raises(ValueError, match="No objects found"):
            harness._download_prefix("bucket", "p", str(tmp_path))


class TestBindHelpers:
    def test_binds_read_dataset_as_a_module_global(self):
        mod = types.ModuleType("test_predictor")
        bind_helpers(mod)
        assert mod.read_dataset is read_dataset

    def test_does_not_clobber_a_predictor_defined_read_dataset(self):
        """The agent's own implementation wins — replacing code it wrote and
        tested would be a worse failure than letting it run."""
        mod = types.ModuleType("test_predictor")
        mod.read_dataset = lambda handle: "mine"
        bind_helpers(mod)
        assert mod.read_dataset({"location": "s3://x/y"}) == "mine"
