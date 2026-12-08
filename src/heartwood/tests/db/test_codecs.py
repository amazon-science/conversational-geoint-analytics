"""The shared asyncpg jsonb codec, :func:`fangorn.heartwood.db.register_jsonb_codec`.

Without a codec asyncpg hands jsonb over the wire as text: a ``dict`` parameter
is rejected and every read returns a ``str``. The codec moves the concern to
connection setup, so a pool created with ``init=register_jsonb_codec`` takes and
returns Python values.

``TestRegistration`` is the regression guard: it pins that the hook registers
exactly ``json.dumps`` / ``json.loads`` for ``pg_catalog.jsonb``.
``TestEncodeDecode`` adds no failure mode of its own while that holds — with
those two functions registered it is a check of the standard library. It is
kept as the codec's behavioural contract (what stores may pass and get back,
and the double-encoding hazard of a pre-dumped string) for whoever swaps the
encoder, e.g. for orjson. It is not coverage of the real driver.

The real driver and PostgreSQL are covered elsewhere:

- a dict round trip, and the encoded text landing as a jsonb object ``->>``
  can read: ``packages/tests/integration/components/xylem/
  test_platform_admin_registry.py`` (server ``metadata`` read back; the
  override ``hidden`` flag read through a generated column computed with
  ``override_definition->>'hidden'``);
- a top-level list round trip: ``packages/tests/integration/capabilities/aspen/
  test_script_lifecycle.py`` re-reads a saved script's ``sdk_scopes``, a
  top-level JSONB array bound as a Python list through the shared codec.

Known gaps (no integration test): a nested-list document (e.g.
``{"rows": [[1, 2], [3, [4, 5]]]}``) surviving the driver, and a pre-dumped
string landing as a jsonb string scalar (``jsonb_typeof = 'string'``).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.db import register_jsonb_codec


@pytest.fixture
def conn() -> MagicMock:
    """A fake connection recording ``set_type_codec`` calls."""
    fake = MagicMock(name="conn")
    fake.set_type_codec = AsyncMock()
    return fake


async def _registered(conn: MagicMock) -> tuple[Any, Any]:
    """Run the codec hook and return the encoder/decoder it registered."""
    await register_jsonb_codec(conn)
    kwargs = conn.set_type_codec.call_args.kwargs
    return kwargs["encoder"], kwargs["decoder"]


class TestRegistration:
    @pytest.mark.asyncio
    async def test_registers_json_codec_for_pg_catalog_jsonb(
        self, conn: MagicMock
    ) -> None:
        await register_jsonb_codec(conn)

        conn.set_type_codec.assert_awaited_once_with(
            "jsonb",
            encoder=json.dumps,
            decoder=json.loads,
            schema="pg_catalog",
        )


class TestEncodeDecode:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "value",
        [
            {"a": 1, "b": "two", "c": None, "d": True},
            {"rows": [[1, 2], [3, [4, 5]]], "tags": ["x", "y"]},
            [1, [2, 3]],
        ],
    )
    async def test_python_value_survives_encode_then_decode(
        self, conn: MagicMock, value: Any
    ) -> None:
        encode, decode = await _registered(conn)

        wire = encode(value)

        assert isinstance(wire, str)
        assert decode(wire) == value
        assert type(decode(wire)) is type(value)

    @pytest.mark.asyncio
    async def test_pre_dumped_string_is_double_encoded(self, conn: MagicMock) -> None:
        """The hazard this codec introduces for any caller that still dumps.

        A ``json.dumps`` result is a ``str``, and the codec encodes a ``str`` as
        a JSON string — so the column would hold a string scalar, not an object.
        Callers must pass the dict itself.
        """
        encode, decode = await _registered(conn)
        dumped = json.dumps({"k": "v"})

        wire = encode(dumped)

        assert wire == json.dumps(dumped)
        assert json.loads(wire) == dumped
        assert decode(wire) == dumped
