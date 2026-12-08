"""Gateway routes — combined router for backward compatibility.

New code should import from servers, tools, or invoke directly.
"""

from fastapi import APIRouter

from fangorn.xylem.api.rest.routes.invoke import (
    _DISCONNECT_GRACE_PERIOD,
    _DISCONNECT_POLL_INTERVAL,
    ClientDisconnectedError,
    _run_with_disconnect_guard,
)
from fangorn.xylem.api.rest.routes.invoke import (
    router as invoke_router,
)
from fangorn.xylem.api.rest.routes.servers import router as servers_router
from fangorn.xylem.api.rest.routes.tools import router as tools_router

router = APIRouter(prefix="/gateway")
router.include_router(servers_router)
router.include_router(tools_router)
router.include_router(invoke_router)

__all__ = [
    "ClientDisconnectedError",
    "_DISCONNECT_GRACE_PERIOD",
    "_DISCONNECT_POLL_INTERVAL",
    "_run_with_disconnect_guard",
    "router",
]
