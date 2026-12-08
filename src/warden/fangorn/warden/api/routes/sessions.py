"""Session CRUD API.

Warden owns session storage. Better-auth's custom adapter routes all
session operations here instead of writing to the UI's database directly.

Every route accepts only the UI's own IdP client (``require_service_principal``):
the UI's adapter, calling with its client_credentials token. Responses
carry the raw session ``token`` because better-auth looks sessions up and
revokes them by it; that is why no other caller may read them.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from fangorn.heartwood.logging import logger
from fangorn.warden.api.dependencies import (
    build_patch_query,
    get_db_pool,
    require_service_principal,
)
from fangorn.warden.auth.jwt_validator import JWTClaims

_UPDATABLE_COLUMNS = frozenset({"expires_at", "ip_address", "user_agent"})

router = APIRouter()


class SessionCreateRequest(BaseModel):
    id: str = Field(description="Session ID (nanoid)")
    token: str = Field(description="Session token (unique, used in cookie)")
    user_id: str = Field(description="Owner user ID")
    expires_at: datetime = Field(description="Session expiry")
    ip_address: str | None = Field(default=None)
    user_agent: str | None = Field(default=None)
    impersonated_by: str | None = Field(default=None)


class SessionResponse(BaseModel):
    id: str
    token: str
    user_id: str
    expires_at: datetime
    ip_address: str | None = None
    user_agent: str | None = None
    impersonated_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class SessionUpdateRequest(BaseModel):
    expires_at: datetime | None = None
    ip_address: str | None = None
    user_agent: str | None = None


class SessionQueryResponse(BaseModel):
    sessions: list[SessionResponse]
    count: int


def _row_to_response(row) -> SessionResponse:
    return SessionResponse(
        id=row["id"],
        token=row["token"],
        user_id=row["user_id"],
        expires_at=row["expires_at"],
        ip_address=row["ip_address"],
        user_agent=row["user_agent"],
        impersonated_by=row["impersonated_by"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.post("/sessions", response_model=SessionResponse, status_code=201)
async def create_session(
    request: Request,
    body: SessionCreateRequest,
    _caller: JWTClaims = Depends(require_service_principal),
) -> SessionResponse:
    """Create a new session."""
    pool = get_db_pool(request)

    row = await pool.fetchrow(
        """
        INSERT INTO sessions (id, token, user_id, expires_at, ip_address, user_agent, impersonated_by)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (id) DO UPDATE SET
            token = EXCLUDED.token,
            user_id = EXCLUDED.user_id,
            expires_at = EXCLUDED.expires_at,
            ip_address = EXCLUDED.ip_address,
            user_agent = EXCLUDED.user_agent,
            impersonated_by = EXCLUDED.impersonated_by,
            updated_at = NOW()
        RETURNING *
        """,
        body.id,
        body.token,
        body.user_id,
        body.expires_at,
        body.ip_address,
        body.user_agent,
        body.impersonated_by,
    )

    logger.info(f"Session created for user {body.user_id}")
    return _row_to_response(row)


@router.get("/sessions/{token}", response_model=SessionResponse)
async def get_session(
    request: Request,
    token: str,
    _caller: JWTClaims = Depends(require_service_principal),
) -> SessionResponse:
    """Get a session by token."""
    pool = get_db_pool(request)

    row = await pool.fetchrow("SELECT * FROM sessions WHERE token = $1", token)
    if row is None:
        raise HTTPException(status_code=404, detail="Session not found")

    return _row_to_response(row)


@router.get("/sessions", response_model=SessionQueryResponse)
async def list_sessions(
    request: Request,
    user_id: str | None = Query(default=None),
    id: str | None = Query(default=None, alias="id"),
    _caller: JWTClaims = Depends(require_service_principal),
) -> SessionQueryResponse:
    """List sessions, filterable by user_id or id."""
    pool = get_db_pool(request)

    if id:
        row = await pool.fetchrow("SELECT * FROM sessions WHERE id = $1", id)
        rows = [row] if row else []
    elif user_id:
        rows = await pool.fetch(
            "SELECT * FROM sessions WHERE user_id = $1 ORDER BY created_at DESC",
            user_id,
        )
    else:
        rows = await pool.fetch(
            "SELECT * FROM sessions ORDER BY created_at DESC LIMIT 100"
        )

    return SessionQueryResponse(
        sessions=[_row_to_response(r) for r in rows],
        count=len(rows),
    )


@router.patch("/sessions/{token}", response_model=SessionResponse)
async def update_session(
    request: Request,
    token: str,
    body: SessionUpdateRequest,
    _caller: JWTClaims = Depends(require_service_principal),
) -> SessionResponse:
    """Update a session (e.g., extend expiry)."""
    pool = get_db_pool(request)

    fields = body.model_dump(exclude_unset=True)
    query, params = build_patch_query(
        "sessions", _UPDATABLE_COLUMNS, "token", token, fields
    )
    if not query:
        raise HTTPException(status_code=400, detail="No fields to update")

    row = await pool.fetchrow(query, *params)

    if row is None:
        raise HTTPException(status_code=404, detail="Session not found")

    return _row_to_response(row)


@router.delete("/sessions/{token}", status_code=204)
async def delete_session(
    request: Request,
    token: str,
    _caller: JWTClaims = Depends(require_service_principal),
) -> None:
    """Delete a session by token."""
    pool = get_db_pool(request)
    await pool.execute("DELETE FROM sessions WHERE token = $1", token)


@router.delete("/sessions", status_code=204)
async def delete_sessions_by_user(
    request: Request,
    user_id: str = Query(description="Delete all sessions for this user"),
    _caller: JWTClaims = Depends(require_service_principal),
) -> None:
    """Delete all sessions for a user (sign-out-all)."""
    pool = get_db_pool(request)
    result = await pool.execute("DELETE FROM sessions WHERE user_id = $1", user_id)
    logger.info(f"Deleted sessions for user {user_id}: {result}")


@router.post("/sessions/cleanup", status_code=200)
async def delete_expired_sessions(
    request: Request,
    _caller: JWTClaims = Depends(require_service_principal),
) -> dict:
    """Delete all expired sessions. Intended for periodic cleanup (cron or manual)."""
    pool = get_db_pool(request)
    result = await pool.execute("DELETE FROM sessions WHERE expires_at < NOW()")
    count = int(result.split(" ")[-1]) if result else 0
    logger.info(f"Cleaned up {count} expired sessions")
    return {"deleted": count}
