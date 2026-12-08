"""Tests for batch scoring services (ModelLoader, UDFBuilder, query_with_udf).

These tests verify the in-process scoring pipeline using real DuckDB
and real sklearn models — no S3 or KServe required.
"""

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.linear_model import LinearRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from fangorn.heartwood.duckdb import AsyncDuckDBPool
from fangorn.roots.mlops.training.services import feature_resolution
from fangorn.roots.mlops.training.services.feature_resolution import (
    is_dataset_ref_schema,
    resolve_feature_order,
)
from fangorn.roots.mlops.training.services.udf_builder import build_arrow_udf


@pytest.fixture
async def pool():
    """Create a DuckDB pool for testing."""
    pool = AsyncDuckDBPool(
        memory_limit_gb=1,
        pool_size=1,
        thread_limit=1,
    )
    yield pool
    await pool.shutdown()


@pytest.fixture
def trained_model():
    """Train a linear regression with asymmetric coefficients (coef=[1, 3])."""
    X = np.array([[1.0, 0.0], [0.0, 1.0], [2.0, 0.0], [0.0, 2.0]])
    y = np.array([1.0, 3.0, 2.0, 6.0])  # y = 1*x1 + 3*x2
    model = LinearRegression(fit_intercept=False)
    model.fit(X, y)
    return model


@pytest.fixture
def input_schema():
    """Input schema with feature order."""
    return {
        "type": "object",
        "properties": {
            "feature_a": {"type": "number"},
            "feature_b": {"type": "number"},
        },
        "x-fangorn-feature-order": ["feature_a", "feature_b"],
    }


class TestBuildArrowUdf:
    """Tests for the Arrow UDF builder."""

    def test_builds_callable(self, trained_model, input_schema):
        udf_fn, param_types, return_type = build_arrow_udf(
            model=trained_model,
            feature_order=["feature_a", "feature_b"],
            input_schema=input_schema,
        )
        assert callable(udf_fn)
        assert param_types == ["DOUBLE", "DOUBLE"]
        assert return_type == "DOUBLE"

    def test_udf_produces_correct_predictions(self, trained_model, input_schema):
        udf_fn, _, _ = build_arrow_udf(
            model=trained_model,
            feature_order=["feature_a", "feature_b"],
            input_schema=input_schema,
        )

        col_a = pa.chunked_array([pa.array([1.0, 3.0, 5.0, 7.0])])
        col_b = pa.chunked_array([pa.array([2.0, 4.0, 6.0, 8.0])])
        result = udf_fn(col_a, col_b)

        expected = trained_model.predict(
            np.array([[1.0, 2.0], [3.0, 4.0], [5.0, 6.0], [7.0, 8.0]])
        )
        np.testing.assert_allclose(
            result.combine_chunks().to_numpy(), expected, rtol=1e-6
        )

    def test_integer_feature_types(self, trained_model):
        schema = {
            "type": "object",
            "properties": {
                "count_a": {"type": "integer"},
                "count_b": {"type": "integer"},
            },
        }
        _, param_types, _ = build_arrow_udf(
            model=trained_model,
            feature_order=["count_a", "count_b"],
            input_schema=schema,
        )
        assert param_types == ["BIGINT", "BIGINT"]


class TestQueryWithUdf:
    """Tests for the pool's query_with_udf method."""

    @pytest.mark.asyncio
    async def test_udf_query_executes(self, pool, trained_model, input_schema):
        """Verify end-to-end: register UDF → query → get predictions."""
        udf_fn, param_types, return_type = build_arrow_udf(
            model=trained_model,
            feature_order=["feature_a", "feature_b"],
            input_schema=input_schema,
        )

        sql = """
            SELECT
                feature_a,
                feature_b,
                __test_udf(feature_a, feature_b) AS prediction
            FROM (
                VALUES (1.0, 2.0), (3.0, 4.0), (5.0, 6.0)
            ) AS t(feature_a, feature_b)
        """

        result = await pool.query_with_udf(
            sql=sql,
            udf_name="__test_udf",
            udf_fn=udf_fn,
            udf_param_types=param_types,
            udf_return_type=return_type,
        )

        assert isinstance(result, pd.DataFrame)
        assert "prediction" in result.columns
        assert len(result) == 3

        expected = trained_model.predict(np.array([[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]]))
        np.testing.assert_allclose(result["prediction"].values, expected, rtol=1e-6)

    @pytest.mark.asyncio
    async def test_udf_cleaned_up_after_query(self, pool, trained_model, input_schema):
        """UDF should not persist on the connection after query completes."""
        udf_fn, param_types, return_type = build_arrow_udf(
            model=trained_model,
            feature_order=["feature_a", "feature_b"],
            input_schema=input_schema,
        )

        await pool.query_with_udf(
            sql="SELECT __cleanup_test(1.0, 2.0) AS pred",
            udf_name="__cleanup_test",
            udf_fn=udf_fn,
            udf_param_types=param_types,
            udf_return_type=return_type,
        )

        with pytest.raises(Exception):
            await pool.query("SELECT __cleanup_test(1.0, 2.0) AS pred")

    @pytest.mark.asyncio
    async def test_udf_with_parquet(self, pool, trained_model, input_schema, tmp_path):
        """Test scoring against a Parquet file."""
        df = pd.DataFrame({
            "feature_a": [1.0, 2.0, 3.0, 4.0, 5.0],
            "feature_b": [10.0, 20.0, 30.0, 40.0, 50.0],
            "label": ["x", "y", "x", "y", "x"],
        })
        parquet_path = tmp_path / "test_data.parquet"
        df.to_parquet(parquet_path)

        udf_fn, param_types, return_type = build_arrow_udf(
            model=trained_model,
            feature_order=["feature_a", "feature_b"],
            input_schema=input_schema,
        )

        sql = f"""
            SELECT *, __parquet_udf(feature_a, feature_b) AS prediction
            FROM read_parquet('{parquet_path}')
        """

        result = await pool.query_with_udf(
            sql=sql,
            udf_name="__parquet_udf",
            udf_fn=udf_fn,
            udf_param_types=param_types,
            udf_return_type=return_type,
        )

        assert len(result) == 5
        assert "prediction" in result.columns
        assert "label" in result.columns

        expected = trained_model.predict(df[["feature_a", "feature_b"]].values)
        np.testing.assert_allclose(result["prediction"].values, expected, rtol=1e-6)


class TestFeatureOrder:
    """Tests that feature ordering is enforced correctly."""

    @pytest.mark.asyncio
    async def test_column_order_affects_predictions(
        self, pool, trained_model, input_schema
    ):
        """Passing columns in wrong order produces different (wrong) predictions.

        The UDF trusts that columns arrive in the order specified by
        feature_order. The SQL generation in ScoreDataset ensures this.
        This test verifies that the model is order-sensitive.
        """
        udf_fn, param_types, return_type = build_arrow_udf(
            model=trained_model,
            feature_order=["feature_a", "feature_b"],
            input_schema=input_schema,
        )

        col_a = pa.chunked_array([pa.array([1.0, 3.0])])
        col_b = pa.chunked_array([pa.array([10.0, 30.0])])

        # Correct order: feature_a=col_a, feature_b=col_b
        result_correct = udf_fn(col_a, col_b).combine_chunks().to_numpy()
        # Wrong order: feature_a=col_b, feature_b=col_a (simulates wrong SQL)
        result_wrong = udf_fn(col_b, col_a).combine_chunks().to_numpy()

        assert not np.allclose(result_correct, result_wrong)


class _RatioFeatures(BaseEstimator, TransformerMixin):
    """Row-local feature engineering that selects its inputs BY NAME.

    Stands in for the ``engineer_features`` derivation a SEADS build ships
    inside its pipeline: given raw columns, it produces the derived ones. It
    indexes ``df["raw_a"]``, so a positionally stacked ndarray breaks it —
    which is what the named-features path exists to prevent.
    """

    def fit(self, X, y=None):
        return self

    def transform(self, X):
        return pd.DataFrame({
            "ratio": X["raw_a"] / (X["raw_b"] + 1.0),
            "total": X["raw_a"] + X["raw_b"],
        })


class _TrackAggregate(BaseEstimator, TransformerMixin):
    """Aggregating feature engineering: many raw rows → one row per group."""

    def fit(self, X, y=None):
        return self

    def transform(self, X):
        return X.groupby("track_id", as_index=False).agg(speed_mean=("raw_a", "mean"))[
            ["speed_mean"]
        ]


@pytest.fixture
def raw_input_pipeline():
    """A pipeline fitted on RAW columns that derives its own features."""
    raw = pd.DataFrame({"raw_a": [1.0, 2.0, 3.0, 4.0], "raw_b": [1.0, 1.0, 2.0, 2.0]})
    y = np.array([0.5, 1.0, 1.5, 2.0])
    pipeline = Pipeline([
        ("features", _RatioFeatures()),
        ("model", LinearRegression()),
    ])
    pipeline.fit(raw, y)
    return pipeline


class TestNamedFeatureModels:
    """A pipeline fitted on a named frame must be fed a named frame."""

    def test_pipeline_scores_from_raw_columns(self, raw_input_pipeline):
        """The UDF selects raw columns; the pipeline derives the features.

        This is the batch-scoring half of the bundled-feature-engineering
        fix: callers never have to supply ``ratio``/``total``.
        """
        udf_fn, param_types, _ = build_arrow_udf(
            model=raw_input_pipeline,
            feature_order=["raw_a", "raw_b"],
            input_schema={},
        )
        assert param_types == ["DOUBLE", "DOUBLE"]

        col_a = pa.chunked_array([pa.array([1.0, 4.0])])
        col_b = pa.chunked_array([pa.array([1.0, 2.0])])
        result = udf_fn(col_a, col_b).combine_chunks().to_numpy()

        expected = raw_input_pipeline.predict(
            pd.DataFrame({"raw_a": [1.0, 4.0], "raw_b": [1.0, 2.0]})
        )
        np.testing.assert_allclose(result, expected, rtol=1e-6)

    def test_plain_estimator_still_gets_an_ndarray(self, trained_model, input_schema):
        """A model fitted on an ndarray has no feature_names_in_ to honour."""
        assert getattr(trained_model, "feature_names_in_", None) is None
        udf_fn, _, _ = build_arrow_udf(
            model=trained_model,
            feature_order=["feature_a", "feature_b"],
            input_schema=input_schema,
        )
        col_a = pa.chunked_array([pa.array([1.0])])
        col_b = pa.chunked_array([pa.array([2.0])])
        assert len(udf_fn(col_a, col_b)) == 1

    def test_aggregating_pipeline_is_rejected_with_a_clear_error(self):
        """An N→1 pipeline cannot run as a per-row UDF — say so explicitly.

        Without the guard DuckDB fails on an Arrow length mismatch, which
        gives no hint that the model aggregates.
        """
        raw = pd.DataFrame({
            "track_id": [1, 1, 2, 2],
            "raw_a": [1.0, 3.0, 5.0, 7.0],
        })
        pipeline = Pipeline([
            ("features", _TrackAggregate()),
            ("model", LinearRegression()),
        ])
        pipeline.fit(raw, np.array([2.0, 6.0]))

        udf_fn, _, _ = build_arrow_udf(
            model=pipeline,
            feature_order=["track_id", "raw_a"],
            input_schema={},
        )
        col_track = pa.chunked_array([pa.array([1.0, 1.0, 2.0, 2.0])])
        col_a = pa.chunked_array([pa.array([1.0, 3.0, 5.0, 7.0])])
        with pytest.raises(ValueError, match="row-preserving"):
            udf_fn(col_track, col_a)


class TestIsDatasetRefSchema:
    def test_detects_dataset_handle_schema(self):
        assert is_dataset_ref_schema({
            "type": "object",
            "properties": {"dataset": {"type": "object"}},
        })

    def test_feature_column_schema_is_not_a_dataset_ref(self, input_schema):
        assert not is_dataset_ref_schema(input_schema)

    def test_empty_schema_is_not_a_dataset_ref(self):
        # No properties means "unknown", not "dataset handle" — the caller
        # falls through to the model either way, but the distinction keeps
        # the predicate honest.
        assert not is_dataset_ref_schema({})
        assert not is_dataset_ref_schema(None)


class TestResolveFeatureOrder:
    """Three sources for the column list, in precedence order."""

    @pytest.fixture(autouse=True)
    def no_s3(self, monkeypatch):
        """Default: the artifact has no readable signature."""
        monkeypatch.setattr(
            feature_resolution, "schemas_for_model_uri", lambda uri: ({}, {})
        )

    @pytest.mark.asyncio
    async def test_prefers_declared_feature_order(
        self, trained_model, input_schema, monkeypatch
    ):
        def _unexpected(uri):
            raise AssertionError("must not read the artifact when the schema answers")

        monkeypatch.setattr(feature_resolution, "schemas_for_model_uri", _unexpected)
        order, schema = await resolve_feature_order(
            input_schema=input_schema, model=trained_model, model_uri="s3://b/m"
        )
        assert order == ["feature_a", "feature_b"]
        assert schema is input_schema

    @pytest.mark.asyncio
    async def test_falls_back_to_mlflow_signature_for_dataset_ref_schema(
        self, raw_input_pipeline, monkeypatch
    ):
        """A dataset-ref capability names no columns; the signature does."""
        signature_schema = {
            "type": "object",
            "properties": {
                "raw_a": {"type": "number"},
                "raw_b": {"type": "number"},
            },
        }
        monkeypatch.setattr(
            feature_resolution,
            "schemas_for_model_uri",
            lambda uri: (signature_schema, {}),
        )
        order, schema = await resolve_feature_order(
            input_schema={"properties": {"dataset": {"type": "object"}}},
            model=raw_input_pipeline,
            model_uri="s3://b/m",
        )
        assert order == ["raw_a", "raw_b"]
        assert schema == signature_schema

    @pytest.mark.asyncio
    async def test_falls_back_to_fitted_feature_names(self):
        """No signature on the artifact → read the model's own column names.

        Uses a pipeline whose first step is a stock sklearn transformer,
        because that is what populates ``feature_names_in_`` — a
        hand-written transformer never calls ``_validate_data`` and so
        records nothing.
        """
        raw = pd.DataFrame({
            "raw_a": [1.0, 2.0, 3.0, 4.0],
            "raw_b": [1.0, 1.0, 2.0, 2.0],
        })
        pipeline = Pipeline([
            ("scale", StandardScaler()),
            ("model", LinearRegression()),
        ])
        pipeline.fit(raw, np.array([0.5, 1.0, 1.5, 2.0]))

        order, schema = await resolve_feature_order(
            input_schema={}, model=pipeline, model_uri="s3://b/m"
        )
        assert order == ["raw_a", "raw_b"]
        assert schema == {}

    @pytest.mark.asyncio
    async def test_returns_empty_when_nothing_names_the_columns(self, trained_model):
        """Refuse to guess: a wrong column order scores silently and wrongly."""
        order, schema = await resolve_feature_order(
            input_schema={}, model=trained_model, model_uri="s3://b/m"
        )
        assert order == []
        assert schema == {}
