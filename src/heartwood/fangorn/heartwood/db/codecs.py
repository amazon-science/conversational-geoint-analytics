"""asyncpg type codecs shared by every Fangorn connection pool.

asyncpg ships jsonb as text unless told otherwise: a ``dict`` parameter is
rejected and every read returns a ``str``. :func:`register_jsonb_codec` installs
a JSON codec per connection so stores bind and receive plain Python values.

It is passed to :func:`asyncpg.create_pool` as ``init=`` rather than folded into
:func:`fangorn.heartwood.db.build_pool_kwargs`, whose contract is that it never sets a
keyword the caller may also pass.

Callers must hand the codec the value itself, never a ``json.dumps`` result: a
``str`` is encoded as a JSON string, so a pre-dumped object lands in the column
as a jsonb string scalar. Values must be JSON-native — use
``model_dump(mode="json")`` for models carrying datetimes or enums.
"""

import json

import asyncpg


async def register_jsonb_codec(conn: asyncpg.Connection) -> None:
    """Register a JSON encoder/decoder for ``jsonb`` on one connection.

    Args:
        conn: A freshly opened connection, as handed to a pool's ``init`` hook.
    """
    await conn.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )
