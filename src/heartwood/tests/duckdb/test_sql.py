"""Tests for the shared DuckDB SQL quoting helpers.

``score_dataset`` interpolates column names into a ``SELECT``, and those names
are not all caller-declared: two of the three sources (an MLflow signature and
``feature_names_in_``) originate inside an agent-authored training script. The
escaping is exercised against real DuckDB as well as asserted structurally,
because quoting is only worth what the engine actually accepts.
"""

import duckdb
import pytest

from fangorn.heartwood.duckdb import sql_quote, sql_quote_identifier

# A name that closes its own quoted identifier and continues the argument list.
# Naively wrapped it becomes ``"a", "b"`` — two identifiers where the generated
# SQL expects one, which changes the UDF's arity and the projected columns.
HOSTILE = 'a", "b'


class TestQuoteIdentifier:
    def test_wraps_a_plain_name_in_double_quotes(self):
        assert sql_quote_identifier("speed_mean") == '"speed_mean"'

    def test_doubles_an_embedded_quote(self):
        assert sql_quote_identifier(HOSTILE) == '"a"", ""b"'

    @pytest.mark.parametrize(
        ("name", "quoted"),
        [
            ("page", '"page"'),
            ("bbox left", '"bbox left"'),
            ('odd "name"', '"odd ""name"""'),
            ("select", '"select"'),
        ],
    )
    def test_quotes_and_escapes(self, name, quoted):
        assert sql_quote_identifier(name) == quoted

    def test_preserves_names_pandas_permits(self):
        """A trained model's feature names are whatever the training frame had,
        so rejecting non-word characters would break legitimate models."""
        for name in ("speed mean", "speed.mean", "vitesse_moyenne_°", "Σ speed"):
            assert sql_quote_identifier(name) == f'"{name}"'

    def test_coerces_a_non_string_name(self):
        """``feature_names_in_`` is a numpy array; an unnamed frame yields
        integer labels, which would raise on ``.replace``."""
        assert sql_quote_identifier(0) == '"0"'


@pytest.fixture
def con():
    """A table holding the hostile column alongside plain ``a`` and ``b``.

    Both halves of the split name have to resolve for the naive form to bind at
    all — otherwise it merely errors, which understates the problem.
    """
    connection = duckdb.connect()
    connection.execute(
        f"CREATE TABLE t ("
        f"{sql_quote_identifier(HOSTILE)} INTEGER, "
        f"{sql_quote_identifier('a')} INTEGER, "
        f"{sql_quote_identifier('b')} INTEGER)"
    )
    connection.execute("INSERT INTO t VALUES (1, 20, 30)")
    yield connection
    connection.close()


class TestAgainstRealDuckDB:
    def test_a_hostile_name_selects_exactly_its_own_column(self, con):
        result = con.execute(f"SELECT {sql_quote_identifier(HOSTILE)} FROM t")
        assert [d[0] for d in result.description] == [HOSTILE]
        assert result.fetchall() == [(1,)]

    def test_naive_wrapping_would_have_split_it_in_two(self, con):
        """The bug shape, pinned so the escape cannot be quietly dropped.

        In ``score_dataset``'s ``udf({feature_cols})`` this is an arity change:
        the model is handed a different number of columns than it was fit on,
        with values from columns it never saw.
        """
        result = con.execute(f'SELECT "{HOSTILE}" FROM t')
        assert [d[0] for d in result.description] == ["a", "b"]
        assert result.fetchall() == [(20, 30)]

    def test_the_generated_projection_keeps_one_argument_per_feature(self, con):
        """The shape ``score_dataset`` builds, with the hostile name in it."""
        feature_cols = ", ".join(sql_quote_identifier(c) for c in (HOSTILE, "b"))
        con.create_function("__t_udf", lambda x, y: x + y, [int, int], int)
        result = con.execute(
            f"SELECT __t_udf({feature_cols}) AS {sql_quote_identifier('out')} FROM t"
        )
        assert result.fetchall() == [(31,)]  # the hostile column (1) + b (30)

    def test_a_statement_smuggled_into_a_name_stays_an_identifier(self):
        name = 'odd "name"; DROP TABLE t; --'
        conn = duckdb.connect()
        conn.execute(f"CREATE TABLE t ({sql_quote_identifier(name)} INTEGER)")
        conn.execute("INSERT INTO t VALUES (7)")

        rows = conn.execute(f"SELECT {sql_quote_identifier(name)} FROM t").fetchall()

        assert rows == [(7,)]


def test_sql_quote_still_escapes_single_quotes():
    assert sql_quote("it's") == "it''s"
