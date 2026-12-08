"""SQL table reference normalization.

Fixes case-mismatched table names in DuckDB queries so plans using
guessed identifiers (e.g. snake_case) resolve correctly against registered
dataset table names.
"""

import re

from fangorn.roots.platform.analytics.models import DatasetInfo

_SQL_TABLE_REF_RE = re.compile(
    r"\b(FROM|JOIN)\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.IGNORECASE
)


def normalize_sql_table_references(
    sql_query: str, dataset_infos: list[DatasetInfo]
) -> str:
    """Fix case-mismatched table references in SQL.

    When a plan uses a guessed table name (e.g., snake_case) but the actual
    registered table uses different casing (e.g., PascalCase), substitute
    the correct name so the query doesn't fail with a catalog error.

    Only replaces identifiers in table positions (after FROM, JOIN) when
    the identifier fuzzy-matches a known table name. Skips replacement if
    the identifier doesn't match any registered table (avoids corrupting
    subqueries, aliases, or column references that happen to follow keywords).
    """
    if not dataset_infos:
        return sql_query

    table_lookup: dict[str, str] = {}
    for di in dataset_infos:
        table_lookup[di.table_name.lower()] = di.table_name
        normalized = re.sub(r"[_\-]", "", di.table_name).lower()
        table_lookup[normalized] = di.table_name

    def _fix_ref(match: re.Match) -> str:
        keyword = match.group(1)
        table_ref = match.group(2)
        fixed = table_lookup.get(table_ref.lower())
        if not fixed:
            normalized = re.sub(r"[_\-]", "", table_ref).lower()
            fixed = table_lookup.get(normalized)
        if fixed and fixed != table_ref:
            return f"{keyword} {fixed}"
        return match.group(0)

    return _SQL_TABLE_REF_RE.sub(_fix_ref, sql_query)
