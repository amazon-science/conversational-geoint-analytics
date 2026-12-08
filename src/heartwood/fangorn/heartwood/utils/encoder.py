import json
import math
from datetime import date, datetime

import numpy as np
import pandas as pd


class SafeEncoder(json.JSONEncoder):
    """A JSONEncoder that safely converts np, pandas, and other types."""

    def _replace_nan_with_none(self, obj):
        if isinstance(obj, list):
            return [self._replace_nan_with_none(item) for item in obj]
        elif isinstance(obj, dict):
            return {
                key: self._replace_nan_with_none(value) for key, value in obj.items()
            }
        elif isinstance(obj, float) and (np.isnan(obj) or math.isnan(obj)):
            return None
        return obj

    def encode(self, obj):
        """Override encode to handle NaN values in dictionaries and lists."""
        obj = self._replace_nan_with_none(obj)
        return super().encode(obj)

    def default(self, obj):
        if isinstance(obj, np.integer):
            return int(obj)
        elif isinstance(obj, np.floating):
            return None if np.isnan(obj) else float(obj)
        elif isinstance(obj, np.ndarray):
            if np.issubdtype(obj.dtype, np.floating):
                result = obj.tolist()
                return self._replace_nan_with_none(result)
            return obj.tolist()
        elif isinstance(obj, np.bool_):
            return bool(obj)
        elif isinstance(obj, (np.datetime64, np.complexfloating)):
            return str(obj)

        elif isinstance(obj, pd.Timestamp):
            return str(obj)
        elif isinstance(obj, pd.DatetimeIndex):
            return [str(x) for x in obj]
        elif isinstance(obj, pd.Series):
            return obj.tolist()
        elif isinstance(obj, pd.DataFrame):
            return obj.to_dict(orient="records")

        elif isinstance(obj, (date, datetime)):
            return str(obj)

        elif pd.isna(obj) and not hasattr(obj, "__len__"):
            return None
        elif isinstance(obj, float) and (np.isnan(obj) or math.isnan(obj)):
            return None

        return super().default(obj)
