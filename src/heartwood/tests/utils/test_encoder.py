"""Tests for SafeEncoder JSON encoder."""

import json
from datetime import date, datetime

import numpy as np
import pandas as pd

from fangorn.heartwood.utils.encoder import SafeEncoder


class TestReplaceNanWithNone:
    def test_nan_in_list(self):
        encoder = SafeEncoder()
        result = encoder._replace_nan_with_none([1.0, float("nan"), 3.0])
        assert result == [1.0, None, 3.0]

    def test_nan_in_dict(self):
        encoder = SafeEncoder()
        result = encoder._replace_nan_with_none({"a": float("nan"), "b": 2.0})
        assert result == {"a": None, "b": 2.0}

    def test_nested_nan(self):
        encoder = SafeEncoder()
        result = encoder._replace_nan_with_none({"data": [1.0, float("nan")]})
        assert result == {"data": [1.0, None]}

    def test_no_nan(self):
        encoder = SafeEncoder()
        result = encoder._replace_nan_with_none([1.0, 2.0, 3.0])
        assert result == [1.0, 2.0, 3.0]

    def test_scalar_passthrough(self):
        encoder = SafeEncoder()
        assert encoder._replace_nan_with_none("hello") == "hello"
        assert encoder._replace_nan_with_none(42) == 42


class TestEncode:
    def test_encode_dict_with_nan(self):
        result = json.dumps({"value": float("nan")}, cls=SafeEncoder)
        assert result == '{"value": null}'

    def test_encode_list_with_nan(self):
        result = json.dumps([1.0, float("nan"), 3.0], cls=SafeEncoder)
        assert result == "[1.0, null, 3.0]"

    def test_encode_normal_data(self):
        result = json.dumps({"key": "value"}, cls=SafeEncoder)
        assert result == '{"key": "value"}'


class TestDefaultNumpyTypes:
    def test_numpy_integer(self):
        result = json.dumps({"val": np.int64(42)}, cls=SafeEncoder)
        assert '"val": 42' in result

    def test_numpy_floating(self):
        result = json.dumps({"val": np.float64(3.14)}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert abs(parsed["val"] - 3.14) < 0.001

    def test_numpy_floating_nan(self):
        result = json.dumps({"val": np.float64("nan")}, cls=SafeEncoder)
        assert '"val": null' in result

    def test_numpy_ndarray(self):
        arr = np.array([1, 2, 3])
        result = json.dumps({"arr": arr}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert parsed["arr"] == [1, 2, 3]

    def test_numpy_ndarray_with_nan(self):
        arr = np.array([1.0, float("nan"), 3.0])
        result = json.dumps({"arr": arr}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert parsed["arr"] == [1.0, None, 3.0]

    def test_numpy_ndarray_integer(self):
        arr = np.array([1, 2, 3], dtype=np.int32)
        result = json.dumps({"arr": arr}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert parsed["arr"] == [1, 2, 3]

    def test_numpy_bool(self):
        result = json.dumps({"flag": np.bool_(True)}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert parsed["flag"] is True

    def test_numpy_datetime64(self):
        dt = np.datetime64("2024-01-15")
        result = json.dumps({"dt": dt}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert "2024-01-15" in parsed["dt"]

    def test_numpy_complex(self):
        c = np.complex128(1 + 2j)
        result = json.dumps({"c": c}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert isinstance(parsed["c"], str)


class TestDefaultPandasTypes:
    def test_pandas_timestamp(self):
        ts = pd.Timestamp("2024-01-15 10:30:00")
        result = json.dumps({"ts": ts}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert "2024-01-15" in parsed["ts"]

    def test_pandas_datetime_index(self):
        idx = pd.DatetimeIndex(["2024-01-01", "2024-01-02"])
        result = json.dumps({"idx": idx}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert len(parsed["idx"]) == 2

    def test_pandas_series(self):
        s = pd.Series([1, 2, 3])
        result = json.dumps({"s": s}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert parsed["s"] == [1, 2, 3]

    def test_pandas_dataframe(self):
        df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
        result = json.dumps({"df": df}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert len(parsed["df"]) == 2
        assert parsed["df"][0]["a"] == 1


class TestDefaultPythonTypes:
    def test_date(self):
        d = date(2024, 1, 15)
        result = json.dumps({"d": d}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert "2024-01-15" in parsed["d"]

    def test_datetime(self):
        dt = datetime(2024, 1, 15, 10, 30, 0)
        result = json.dumps({"dt": dt}, cls=SafeEncoder)
        parsed = json.loads(result)
        assert "2024-01-15" in parsed["dt"]

    def test_scalar_nan_float(self):
        result = json.dumps({"val": float("nan")}, cls=SafeEncoder)
        assert '"val": null' in result
