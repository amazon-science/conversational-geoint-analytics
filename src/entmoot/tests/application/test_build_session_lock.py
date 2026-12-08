"""Tests for BuildSessionLock."""

from fangorn.entmoot.application.builds import BuildSessionLock


class _KV:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set_if_absent(self, key: str, value: str, ttl: int | None = None) -> bool:
        return self.values.setdefault(key, value) == value

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)


class TestBuildSessionLock:
    async def test_a_stale_release_leaves_a_newer_build_holding_the_session(
        self,
    ) -> None:
        kv = _KV()
        lock = BuildSessionLock(kv, "ws-1", "s-1")
        await lock.acquire("b-1", ttl_s=60)
        await lock.release("b-1")
        await lock.acquire("b-2", ttl_s=60)

        await lock.release("b-1")

        assert await lock.holder() == "b-2"
