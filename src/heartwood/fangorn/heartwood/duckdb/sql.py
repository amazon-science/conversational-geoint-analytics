"""Shared SQL quoting helpers for generated DuckDB statements.

Column names reaching a generated SELECT do not all come from a caller's
declared schema. A model-backed capability can source them from the MLflow
signature inside the artifact, or from ``feature_names_in_`` off the unpickled
estimator — both of which originate in an agent-authored training script. None
of those is a trusted literal, and a name containing a double quote closes a
quoted identifier and injects into the statement.
"""

__all__ = ["sql_quote", "sql_quote_identifier"]


def sql_quote_identifier(name: str) -> str:
    """Return ``name`` as a safely quoted SQL identifier.

    Doubles embedded quotes, which is the SQL standard escape DuckDB and
    PostgreSQL both accept. Quoting rather than rejecting non-word characters
    keeps legitimate columns — pandas permits spaces, dots and unicode in
    column labels, and a trained model's feature names are whatever the
    training DataFrame had.

    Args:
        name: The raw identifier (coerced with ``str``, since a numpy
            ``feature_names_in_`` or an unnamed frame yields non-string labels).

    Returns:
        The identifier wrapped in double quotes, with any internal quote
        doubled.
    """
    escaped = str(name).replace('"', '""')
    return f'"{escaped}"'


def sql_quote(value: str) -> str:
    """Escape a value for use inside a SQL single-quoted string literal."""
    return value.replace("'", "''")
