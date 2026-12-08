"""Cluster-mode safety of the Valkey client: no command may span hash slots.

Valkey in cluster mode (the valkey-operator ``ValkeyCluster`` used locally) and
ElastiCache Serverless both reject a multi-key command, and a MULTI/EXEC
transaction, whose keys hash to different slots with ``CROSSSLOT`` — even when
a single shard owns every slot. A standalone Valkey accepts them, so the bug is
invisible until the client meets a cluster.

The fake connection below computes ``redis.crc.key_slot`` for every multi-key
command and every transactional pipeline and raises the server's ``CROSSSLOT``
error when the slots differ, so these tests fail the way a cluster would.

The static guard at the bottom is an allowlist. Only ``ValkeyClient``'s module
may import redis; every command sent through its connection, or through a
pipeline or pub/sub object made from it (including ones it hands out to other
modules), must be a single-key command, a multi-key-capable command called with
exactly one countable key, or an explicitly exempted command. A connection,
pipeline or pub/sub object used where the scan cannot follow it (passed to a
helper, read as a bound method, put in a container) fails too. Anything else
fails.
"""

import ast
import fnmatch
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from redis.crc import key_slot
from redis.exceptions import ResponseError

from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient

ENTMOOT_SRC = Path(__file__).resolve().parents[2] / "fangorn" / "entmoot"
CLIENT_MODULE = ENTMOOT_SRC / "infrastructure" / "clients" / "valkey.py"

# Commands that take exactly one key by signature: the server rejects any other
# arity, so whatever the call site passes cannot span slots.
SINGLE_KEY_COMMANDS = frozenset({
    "expire",
    "get",
    "hgetall",
    "hset",
    "incr",
    "set",
    "xack",
    "xadd",
    "xautoclaim",
    "xgroup_create",
    "xgroup_delconsumer",
    "xinfo_consumers",
    "xpending_range",
    "xrange",
    "xtrim",
    "zadd",
    "zrangebyscore",
    "zrem",
    "zremrangebyrank",
    "zremrangebyscore",
    "zscore",
})

# Commands that accept several keys; allowed only with exactly one countable
# key. A hash-tagged multi-key call is not proven safe here: allowing one needs
# the guard extended to check the tags.
MULTI_KEY_COMMANDS = frozenset({
    "delete",
    "exists",
    "mget",
    "touch",
    "unlink",
    "xread",
    "xreadgroup",
})

# Commands that never raise CROSSSLOT, with the reason. ``pipeline`` is not here:
# it is checked separately (it must be non-transactional).
EXEMPT_COMMANDS = {
    "ping": "keyless liveness probe",
    "aclose": "closes the client's own connections; sends no command",
    "scan": "keyless cursor iteration; no key arguments to hash",
    "publish": "takes a channel, not a key; non-sharded PUBLISH is cluster-wide",
    "pubsub": "factory for a PubSub object; its own calls are checked here too",
    "subscribe": "takes channels, not keys; non-sharded SUBSCRIBE is never slotted",
    "unsubscribe": "takes channels, not keys; non-sharded UNSUBSCRIBE",
    "listen": "reads already-subscribed messages; sends no keyed command",
    "get_message": "reads already-subscribed messages; sends no keyed command",
    "execute": (
        "flushes a non-transactional pipeline: each queued command is checked "
        "at its own call site, and without MULTI/EXEC no cross-command slot rule"
    ),
}

FIX_HINT = (
    "Cluster mode (ElastiCache Serverless, the local ValkeyCluster) rejects keys "
    "that span hash slots with CROSSSLOT. To fix: a command taking exactly one "
    "key goes in SINGLE_KEY_COMMANDS; a multi-key command must be split into "
    "single-key calls in a non-transactional pipeline; a command that cannot "
    "raise CROSSSLOT goes in EXEMPT_COMMANDS with the reason. A pipeline must "
    "pass transaction=False. Only ValkeyClient's module may import redis; "
    "a receiver must not be passed around where the scan cannot follow it."
)


@pytest.fixture
def exec_strings() -> dict[str, str]:
    """Three JSON string keys under one prefix that hash to different slots."""
    keys = _cross_slot_keys("test:exec/", ["e1", "e2", "e3"])
    return {k: json.dumps({"id": k.rsplit("/", 1)[1]}) for k in keys}


@pytest.fixture
def exec_hashes() -> dict[str, dict[str, str]]:
    """Three execution hashes under one prefix that hash to different slots."""
    keys = _cross_slot_keys("test:exec:", ["e1", "e2", "e3"])
    return {k: {"status": "running", "id": k.rsplit(":", 1)[1]} for k in keys}


@pytest.fixture
def client_factories() -> frozenset[str]:
    """ValkeyClient methods that hand a raw redis receiver to their callers."""
    return _client_factories(CLIENT_MODULE.read_text())


def _assert_same_slot(command: str, keys: list[str]) -> None:
    """Raise the server's CROSSSLOT error when ``keys`` span hash slots."""
    slots = {key_slot(k.encode()) for k in keys}
    if len(slots) > 1:
        raise ResponseError(
            f"CROSSSLOT Keys in request don't hash to the same slot ({command})"
        )


class _SlotCheckingPipeline:
    """Pipeline fake: a transactional one is a MULTI/EXEC and is slot-checked."""

    def __init__(self, conn: "_SlotCheckingConn", transaction: bool) -> None:
        self._conn = conn
        self.transaction = transaction
        self._queue: list[tuple[str, str]] = []

    def get(self, key: str) -> "_SlotCheckingPipeline":
        self._queue.append(("get", key))
        return self

    def hgetall(self, key: str) -> "_SlotCheckingPipeline":
        self._queue.append(("hgetall", key))
        return self

    async def execute(self) -> list[Any]:
        if self.transaction:
            _assert_same_slot("MULTI/EXEC", [key for _, key in self._queue])
        self._conn.pipelines.append(self)
        results = [await getattr(self._conn, cmd)(key) for cmd, key in self._queue]
        self._queue = []
        return results


class _SlotCheckingConn:
    """In-memory redis.asyncio stand-in that enforces cluster slot rules."""

    def __init__(
        self,
        strings: dict[str, str] | None = None,
        hashes: dict[str, dict[str, str]] | None = None,
        page_size: int = 2,
    ) -> None:
        self.strings = strings or {}
        self.hashes = hashes or {}
        self.page_size = page_size
        self.pipelines: list[_SlotCheckingPipeline] = []

    async def scan(
        self, cursor: int = 0, match: str = "*", count: int = 10
    ) -> tuple[int, list[str]]:
        keys = sorted(
            k for k in [*self.strings, *self.hashes] if fnmatch.fnmatchcase(k, match)
        )
        page = keys[cursor : cursor + self.page_size]
        next_cursor = cursor + self.page_size
        return (0 if next_cursor >= len(keys) else next_cursor), page

    async def get(self, key: str) -> str | None:
        return self.strings.get(key)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def mget(self, *keys: str) -> list[str | None]:
        _assert_same_slot("MGET", list(keys))
        return [self.strings.get(k) for k in keys]

    def pipeline(self, transaction: bool = True) -> _SlotCheckingPipeline:
        # redis-py's default is transaction=True (MULTI/EXEC).
        return _SlotCheckingPipeline(self, transaction)


def _cross_slot_keys(prefix: str, suffixes: list[str]) -> list[str]:
    """Return ``prefix + suffix`` keys, asserting they really span slots."""
    keys = [prefix + s for s in suffixes]
    assert len({key_slot(k.encode()) for k in keys}) > 1
    return keys


def _client(conn: _SlotCheckingConn) -> ValkeyClient:
    client = ValkeyClient(url="redis://test:6379", prefix="test:", pool_size=5)
    client._conn = conn
    return client


def _is_redis(module: str | None) -> bool:
    return (module or "").split(".")[0] == "redis"


def _redis_names(tree: ast.Module) -> set[str]:
    """Local names bound by the module's redis imports."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(
                a.asname or a.name.split(".")[0]
                for a in node.names
                if _is_redis(a.name)
            )
        elif isinstance(node, ast.ImportFrom) and _is_redis(node.module):
            names.update(a.asname or a.name for a in node.names)
    return names


def _imports_redis(source: str) -> bool:
    """Whether ``source`` imports redis: statically or by a literal module name."""
    tree = ast.parse(source)
    if _redis_names(tree):
        return True
    return any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func).split(".")[-1] in {"import_module", "__import__"}
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and _is_redis(str(node.args[0].value))
        for node in ast.walk(tree)
    )


def _root_name(expr: ast.expr) -> str | None:
    while isinstance(expr, (ast.Attribute, ast.Call)):
        expr = expr.value if isinstance(expr, ast.Attribute) else expr.func
    return expr.id if isinstance(expr, ast.Name) else None


class _ReceiverScan:
    """Finds every expression in a module that is a redis command receiver.

    Receivers are any ``<x>._conn``, anything assigned from a call built from a
    redis import (or from a name assigned from one), anything assigned from a
    receiver, un-awaited calls on a receiver (pipeline/pubsub factories and
    chained pipeline commands), and the call or attribute read of a ValkeyClient
    member that hands one out (``factories``). Tracking is by target text per
    module, not per scope: an over-approximation that can only flag more calls,
    never fewer. Whatever tracking cannot follow is an escape (``escapes``).
    """

    def __init__(self, tree: ast.Module, factories: frozenset[str]) -> None:
        self._redis = _redis_names(tree)
        self._factories = factories
        self.names: set[str] = set()
        bindings = list(self._bindings(tree))
        while True:
            before = len(self.names) + len(self._redis)
            for target, value in bindings:
                if self.is_receiver(value) or self._is_redis_built(value):
                    self.names.add(ast.unparse(target))
                elif _root_name(value) in self._redis:
                    # ``R = aioredis.Redis``: R() then builds a connection.
                    self._redis.add(ast.unparse(target))
            if len(self.names) + len(self._redis) == before:
                break

    @staticmethod
    def _bindings(tree: ast.Module) -> Iterator[tuple[ast.expr, ast.expr]]:
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    yield target, node.value
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value:
                yield node.target, node.value
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None:
                        yield item.optional_vars, item.context_expr

    def _is_redis_built(self, expr: ast.expr) -> bool:
        return isinstance(expr, ast.Call) and _root_name(expr) in self._redis

    def is_receiver(self, expr: ast.expr) -> bool:
        if isinstance(expr, ast.Await):
            # An awaited command returns data, except a client factory call.
            inner = expr.value
            return (
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Attribute)
                and inner.func.attr in self._factories
            )
        if isinstance(expr, ast.Attribute) and expr.attr in {"_conn", *self._factories}:
            # ``x._conn``, or a factory read as an attribute (a property).
            return True
        if isinstance(expr, (ast.Name, ast.Attribute)):
            return ast.unparse(expr) in self.names
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
            if expr.func.attr in self._factories:
                return True
            return self.is_receiver(expr.func.value)
        return False

    def escapes(self, tree: ast.Module, factories: frozenset[str]) -> Iterator[ast.AST]:
        """Receivers and redis names used where tracking cannot follow them.

        A receiver may be called on (``r.cmd()``), awaited, assigned to a plain
        name or attribute, entered by ``with``, compared, iterated when it is a
        call's result, handed to a redis constructor, or returned by a function
        in ``factories``. Anything else (passed as an argument, put in a
        container or tuple, read as a bound method, combined by ``or``/``and``/
        ``if``-``else``) could reach a command the scan never sees. A redis
        name or attribute passed as an argument (``getattr(aioredis, ...)``)
        could build a connection the scan never sees.
        """
        parents = {
            child: node
            for node in ast.walk(tree)
            for child in ast.iter_child_nodes(node)
        }
        for node in ast.walk(tree):
            parent = parents.get(node)
            if isinstance(parent, ast.keyword):
                parent = parents.get(parent)
            if (
                isinstance(node, (ast.Name, ast.Attribute))
                and _root_name(node) in self._redis
                and isinstance(parent, ast.Call)
                and node is not parent.func
                and not self._is_redis_built(parent)
            ):
                yield node
                continue
            if not isinstance(node, ast.expr) or not self.is_receiver(node):
                continue
            if isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)):
                continue
            if not self._is_followed(node, parent, parents, factories):
                yield node

    def _is_followed(
        self,
        node: ast.expr,
        parent: ast.AST | None,
        parents: dict[ast.AST, ast.AST],
        factories: frozenset[str],
    ) -> bool:
        if isinstance(parent, ast.Attribute):
            # ``r.cmd(...)``, or setting an attribute on a receiver.
            return isinstance(parent.ctx, ast.Store) or (
                isinstance(parents.get(parent), ast.Call)
                and parents[parent].func is parent
            )
        if isinstance(parent, ast.keyword):
            parent = parents.get(parent)
        if isinstance(parent, ast.Call):
            # Called, or handed to a redis constructor (``from_url(retry=...)``).
            return parent.func is node or self._is_redis_built(parent)
        if isinstance(parent, (ast.Await, ast.Expr, ast.Compare)):
            return True
        if isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = (
                parent.targets if isinstance(parent, ast.Assign) else [parent.target]
            )
            return all(isinstance(t, (ast.Name, ast.Attribute)) for t in targets)
        if isinstance(parent, ast.withitem):
            return parent.optional_vars is None or isinstance(
                parent.optional_vars, (ast.Name, ast.Attribute)
            )
        if isinstance(parent, (ast.For, ast.AsyncFor)):
            return parent.iter is node and isinstance(node, ast.Call)
        if isinstance(parent, ast.Return):
            func = parent
            while func is not None and not isinstance(
                func, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                func = parents.get(func)
            return func is not None and func.name in factories
        return False

    def command_calls(self, tree: ast.Module) -> Iterator[ast.Call]:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and self.is_receiver(node.func.value)
            ):
                yield node


def _client_factories(source: str) -> frozenset[str]:
    """Names of functions in ``source`` that return a redis receiver."""
    tree = ast.parse(source)
    scan = _ReceiverScan(tree, frozenset())
    return frozenset(
        func.name
        for func in ast.walk(tree)
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef))
        for node in ast.walk(func)
        if isinstance(node, ast.Return)
        and node.value is not None
        and scan.is_receiver(node.value)
    )


def _key_count(call: ast.Call) -> int | None:
    """How many keys a multi-key-capable call names, or None if uncountable."""
    if any(kw.arg is None for kw in call.keywords):
        return None
    if call.func.attr in {"xread", "xreadgroup"}:
        position = 0 if call.func.attr == "xread" else 2
        streams = next((kw.value for kw in call.keywords if kw.arg == "streams"), None)
        if streams is None and len(call.args) > position:
            streams = call.args[position]
        if not isinstance(streams, ast.Dict) or None in streams.keys:
            return None
        return len(streams.keys)
    args = call.args
    if call.func.attr == "mget" and len(args) == 1:
        # MGET also takes a list of keys as its lone argument.
        if isinstance(args[0], (ast.List, ast.Tuple)):
            args = args[0].elts
        elif not isinstance(args[0], (ast.Constant, ast.JoinedStr)):
            return None
    if any(isinstance(a, ast.Starred) for a in args):
        return None
    return len(args)


def _violation(call: ast.Call) -> str | None:
    """Why ``call`` could raise CROSSSLOT in cluster mode, or None if it cannot."""
    command = call.func.attr
    if command in SINGLE_KEY_COMMANDS or command in EXEMPT_COMMANDS:
        return None
    if command == "pipeline":
        is_non_transactional = any(
            kw.arg == "transaction"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is False
            for kw in call.keywords
        )
        return None if is_non_transactional else "transactional pipeline"
    if command in MULTI_KEY_COMMANDS:
        count = _key_count(call)
        if count is None:
            return "multi-key command whose keys cannot be counted statically"
        return None if count == 1 else "multi-key command with more than one key"
    return "command not in the single-key, multi-key or exempt tables"


def _violations(source: str, factories: frozenset[str], where: str) -> list[str]:
    tree = ast.parse(source)
    scan = _ReceiverScan(tree, factories)
    return [
        f"{where}:{call.lineno} {call.func.attr}: {reason}"
        for call in scan.command_calls(tree)
        if (reason := _violation(call)) is not None
    ] + [
        f"{where}:{node.lineno} {ast.unparse(node)}: escapes the receiver scan"
        for node in scan.escapes(tree, factories)
    ]


def _commands(source: str, factories: frozenset[str]) -> set[str]:
    tree = ast.parse(source)
    return {c.func.attr for c in _ReceiverScan(tree, factories).command_calls(tree)}


def _entmoot_sources() -> list[Path]:
    return sorted(ENTMOOT_SRC.rglob("*.py"))


def _snippet(body: str) -> str:
    """A ValkeyClient-like module whose method body is ``body``."""
    indented = "\n".join(f"        {line}" for line in body.splitlines())
    return (
        "import redis.asyncio as aioredis\n\n"
        "class Client:\n"
        "    def __init__(self):\n"
        "        self._conn = aioredis.from_url('redis://valkey:6379')\n\n"
        "    async def run(self, a, b, keys):\n"
        f"{indented}\n"
    )


class TestFakeEnforcesClusterRules:
    @pytest.mark.asyncio
    async def test_mget_across_slots_is_rejected(self, exec_strings):
        conn = _SlotCheckingConn(strings=exec_strings)
        with pytest.raises(ResponseError, match="CROSSSLOT"):
            await conn.mget(*exec_strings)

    @pytest.mark.asyncio
    async def test_transaction_across_slots_is_rejected(self, exec_hashes):
        pipe = _SlotCheckingConn(hashes=exec_hashes).pipeline()
        for key in exec_hashes:
            pipe.hgetall(key)
        with pytest.raises(ResponseError, match="CROSSSLOT"):
            await pipe.execute()


class TestGetPrefixJson:
    @pytest.mark.asyncio
    async def test_reads_keys_across_slots(self, exec_strings):
        results = await _client(
            _SlotCheckingConn(strings=exec_strings)
        ).get_prefix_json("exec/")
        assert sorted(k for k, _ in results) == ["exec/e1", "exec/e2", "exec/e3"]
        assert {v["id"] for _, v in results} == {"e1", "e2", "e3"}

    @pytest.mark.asyncio
    async def test_batches_without_a_transaction(self, exec_strings):
        conn = _SlotCheckingConn(strings=exec_strings)
        await _client(conn).get_prefix_json("exec/")
        assert conn.pipelines
        assert not any(p.transaction for p in conn.pipelines)

    @pytest.mark.asyncio
    async def test_empty_prefix_returns_empty(self):
        results = await _client(_SlotCheckingConn()).get_prefix_json("exec/")
        assert results == []

    @pytest.mark.asyncio
    async def test_skips_invalid_json(self):
        conn = _SlotCheckingConn(
            strings={"test:exec/e1": json.dumps({"id": "e1"}), "test:exec/e2": "bad!"}
        )
        results = await _client(conn).get_prefix_json("exec/")
        assert results == [("exec/e1", {"id": "e1"})]

    @pytest.mark.asyncio
    async def test_skips_keys_deleted_between_scan_and_get(self, exec_strings):
        conn = _SlotCheckingConn(strings=exec_strings)
        original_get = conn.get

        async def vanishing_get(key: str) -> str | None:
            return None if key.endswith("e2") else await original_get(key)

        conn.get = vanishing_get
        results = await _client(conn).get_prefix_json("exec/")
        assert sorted(k for k, _ in results) == ["exec/e1", "exec/e3"]


class TestScanHashes:
    @pytest.mark.asyncio
    async def test_reads_hashes_across_slots(self, exec_hashes):
        results = await _client(_SlotCheckingConn(hashes=exec_hashes)).scan_hashes(
            "exec:"
        )
        assert sorted(k for k, _ in results) == ["exec:e1", "exec:e2", "exec:e3"]
        assert all(v["status"] == "running" for _, v in results)

    @pytest.mark.asyncio
    async def test_batches_without_a_transaction(self, exec_hashes):
        conn = _SlotCheckingConn(hashes=exec_hashes)
        await _client(conn).scan_hashes("exec:")
        assert conn.pipelines
        assert not any(p.transaction for p in conn.pipelines)


class TestPipelineHelper:
    @pytest.mark.asyncio
    async def test_pipeline_is_not_a_cross_slot_transaction(self, exec_hashes):
        pipe = _client(_SlotCheckingConn(hashes=exec_hashes)).pipeline()
        for key in exec_hashes:
            pipe.hgetall(key)
        values = await pipe.execute()
        assert [v["id"] for v in values] == ["e1", "e2", "e3"]


class TestNoCrossSlotCallsInSource:
    """Static allowlist over every entmoot module that talks to Valkey.

    Only ``ValkeyClient`` holds a redis connection; the pipeline and pub/sub
    objects it hands out are followed into their callers. A command the tables
    do not cover fails here instead of on a cluster.
    """

    def test_only_the_client_module_imports_redis(self):
        importers = [p for p in _entmoot_sources() if _imports_redis(p.read_text())]
        assert importers == [CLIENT_MODULE], FIX_HINT

    def test_client_module_is_scanned(self, client_factories):
        commands = _commands(CLIENT_MODULE.read_text(), client_factories)
        assert {"get", "set", "pipeline", "xreadgroup", "delete"} <= commands

    def test_client_hands_out_its_pipeline_and_pubsub(self, client_factories):
        assert client_factories == {"pipeline", "subscribe"}

    def test_every_command_is_allowlisted(self, client_factories):
        offenders = [
            offender
            for path in _entmoot_sources()
            for offender in _violations(
                path.read_text(), client_factories, str(path.relative_to(ENTMOOT_SRC))
            )
        ]
        assert offenders == [], FIX_HINT

    def test_exempt_commands_carry_a_reason(self):
        assert all(reason.strip() for reason in EXEMPT_COMMANDS.values())
        assert not EXEMPT_COMMANDS.keys() & SINGLE_KEY_COMMANDS
        assert not EXEMPT_COMMANDS.keys() & MULTI_KEY_COMMANDS
        assert not SINGLE_KEY_COMMANDS & MULTI_KEY_COMMANDS


class TestGuardFailsClosed:
    """The guard rejects what it does not know, on any redis-derived receiver."""

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param("await self._conn.eval('return 1', 2, a, b)", id="eval"),
            pytest.param("await self._conn.evalsha('abc', 1, a)", id="evalsha"),
            pytest.param("await self._conn.exists(a, b)", id="exists-two-keys"),
            pytest.param("await self._conn.blpop(a, b)", id="blpop"),
            pytest.param("await self._conn.smove(a, b, 'm')", id="smove"),
            pytest.param("await self._conn.copy(a, b)", id="copy"),
            pytest.param("await self._conn.delete(*keys)", id="delete-starred"),
            pytest.param("await self._conn.mget(a, b)", id="mget-two-keys"),
            pytest.param("await self._conn.mget(keys)", id="mget-key-list"),
            pytest.param(
                "await self._conn.xread({a: '0', b: '0'})", id="xread-two-streams"
            ),
            pytest.param("await self._conn.xread(streams)", id="xread-streams-var"),
            pytest.param("await self._conn.frobnicate(a)", id="unknown-command"),
            pytest.param(
                "await self._conn.execute_command('MGET', a, b)", id="raw-command"
            ),
            pytest.param("pipe = self._conn.pipeline()", id="transactional"),
            pytest.param(
                "pipe = self._conn.pipeline(transaction=False)\n"
                "pipe.sunionstore(a, [a, b])",
                id="via-pipeline",
            ),
            pytest.param("conn = self._conn\nawait conn.rename(a, b)", id="via-alias"),
            pytest.param(
                "other = aioredis.Redis()\nawait other.mget(a, b)",
                id="second-connection",
            ),
            pytest.param(
                "R = aioredis.Redis\nother = R()\nawait other.mget(a, b)",
                id="second-connection-via-class-alias",
            ),
            pytest.param(
                "other = getattr(aioredis, 'Redis')()\nawait other.mget(a, b)",
                id="second-connection-via-getattr",
            ),
            pytest.param(
                "other = getattr(aioredis.client, 'Redis')()\nawait other.mget(a, b)",
                id="second-connection-via-getattr-attribute",
            ),
            pytest.param("await _helper(self._conn, a, b)", id="passed-to-helper"),
            pytest.param("f = self._conn.mget\nawait f(a, b)", id="bound-method"),
            pytest.param(
                "await getattr(self._conn, 'mget')(a, b)", id="getattr-command"
            ),
            pytest.param(
                "conn, n = self._conn, 1\nawait conn.mget(a, b)", id="tuple-unpack"
            ),
            pytest.param(
                "for conn in [self._conn]:\n    await conn.mget(a, b)", id="in-a-list"
            ),
            pytest.param(
                "conn = self._conn or None\nawait conn.mget(a, b)", id="bool-op"
            ),
        ],
    )
    def test_rejects(self, body):
        assert _violations(_snippet(body), frozenset(), "snippet") != []

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param("await self._conn.get(a)", id="single-key"),
            pytest.param("await self._conn.delete(a)", id="delete-one-key"),
            pytest.param(
                "await self._conn.xreadgroup('g', 'c', streams={a: '>'})",
                id="xreadgroup-one-stream",
            ),
            pytest.param(
                "pipe = self._conn.pipeline(transaction=False)\npipe.get(a)",
                id="pipeline-single-key",
            ),
        ],
    )
    def test_accepts(self, body):
        assert _violations(_snippet(body), frozenset(), "snippet") == []

    def test_follows_a_handed_out_pipeline_into_its_caller(self):
        caller = "async def f(valkey, a, b):\n    pipe = valkey.pipeline()\n"
        caller += "    pipe.blpop(a, b)\n"
        assert _violations(caller, frozenset({"pipeline"}), "caller") != []

    def test_follows_a_handed_out_pubsub_into_its_caller(self):
        caller = "async def f(valkey, a, b):\n    ps = await valkey.subscribe(a)\n"
        caller += "    await ps.ssubscribe(a, b)\n"
        assert _violations(caller, frozenset({"subscribe"}), "caller") != []

    def test_follows_a_handed_out_property_into_its_caller(self):
        client = _snippet("pass") + "\n    @property\n    def raw(self):\n"
        client += "        return self._conn\n"
        factories = _client_factories(client)
        caller = "async def f(valkey, a, b):\n    await valkey.raw.mget(a, b)\n"
        assert _violations(caller, factories, "caller") != []

    def test_rejects_a_caller_re_handing_out_a_pipeline(self):
        caller = "def pipe_of(valkey):\n    return valkey.pipeline()\n\n"
        caller += "async def f(valkey, a, b):\n    pipe_of(valkey).blpop(a, b)\n"
        assert _violations(caller, frozenset({"pipeline"}), "caller") != []

    def test_rejects_reaching_into_the_client_connection(self):
        caller = "async def f(valkey, a, b):\n    await valkey._conn.mget(a, b)\n"
        assert _violations(caller, frozenset(), "caller") != []

    @pytest.mark.parametrize(
        "source",
        [
            "import redis",
            "import redis.asyncio as aioredis",
            "from redis import Redis",
            "from redis.asyncio import Redis",
            "import importlib\nimportlib.import_module('redis.asyncio')",
            "__import__('redis')",
        ],
    )
    def test_detects_a_redis_import(self, source):
        assert _imports_redis(source)

    @pytest.mark.parametrize(
        "source",
        [
            "import json",
            "from fangorn.heartwood.logging import logger",
            "import redisx",
        ],
    )
    def test_ignores_other_imports(self, source):
        assert not _imports_redis(source)
