"""Port the sandbox invoker uses to apply the platform tool controls."""

from typing import Protocol


class IToolPolicy(Protocol):
    """Decides, per call, how fast a principal may call tools."""

    async def check_rate(self, principal_id: str | None, qualified_name: str) -> None:
        """Charge one call to ``principal_id``; raise ``ToolRateLimitedError`` if over.

        The call counts against the tool's own limit, its server's, and the
        principal's global one.
        """
        ...


__all__ = ["IToolPolicy"]
