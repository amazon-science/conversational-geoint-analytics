"""JSON serialization helpers for DataFrame-derived REST payloads.

Converts pandas/numpy scalar types into JSON-native Python values. Shared
by the dataset and object data endpoints so the type mapping stays in one
place.
"""

from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd


def to_json_serializable(value: Any) -> Any:
    """Convert a pandas/numpy value to a JSON-serializable Python type."""
    if value is None:
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        if np.isnan(value):
            return None
        return float(value)
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, pd.Timedelta):
        return str(value)
    if pd.isna(value):
        return None
    return value


def sanitize_row_dict(row_dict: dict[str, Any]) -> dict[str, Any]:
    """Convert every value in a DataFrame row dict to a JSON-serializable type."""
    return {k: to_json_serializable(v) for k, v in row_dict.items()}


__all__ = ["sanitize_row_dict", "to_json_serializable"]
