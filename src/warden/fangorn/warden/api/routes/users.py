"""User CRUD API.

Warden owns user identity storage. Better-auth's custom adapter routes all
user operations here instead of writing to the UI's database directly. Every
route admits only the UI's own IdP client (``require_service_principal``),
except the read-only directory search (``GET /users/search``) the members view
makes as the user, which returns only who a user is: never their role or ban
state.

``users.role`` is not writable here: it comes only from verified IdP claims,
mapped when the UI writes an account's id_token (``POST /account``).
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from fangorn.heartwood.logging import logger
from fangorn.warden.api.dependencies import (
    build_patch_query,
    get_current_user,
    get_db_pool,
    require_service_principal,
)
from fangorn.warden.auth.jwt_validator import JWTClaims

_UPDATABLE_COLUMNS = frozenset({
    "email",
    "name",
    "image",
    "email_verified",
    "banned",
    "ban_reason",
    "ban_expires",
})

#: The shortest directory query (once trimmed); with the limit it bounds one
#: response, not the directory.
DIRECTORY_QUERY_MIN_LENGTH = 3
DIRECTORY_QUERY_MAX_LENGTH = 100

router = APIRouter()


class UserCreateRequest(BaseModel):
    id: str = Field(description="User ID (nanoid)")
    email: str = Field(description="Email address (unique)")
    name: str | None = Field(default=None)
    image: str | None = Field(default=None)
    email_verified: bool = Field(default=False)
    banned: bool = Field(default=False)
    ban_reason: str | None = Field(default=None)
    ban_expires: datetime | None = Field(default=None)


class UserResponse(BaseModel):
    id: str
    email: str
    name: str | None = None
    image: str | None = None
    email_verified: bool = False
    role: str = "user"
    banned: bool = False
    ban_reason: str | None = None
    ban_expires: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class UserUpdateRequest(BaseModel):
    email: str | None = None
    name: str | None = None
    image: str | None = None
    email_verified: bool | None = None
    banned: bool | None = None
    ban_reason: str | None = None
    ban_expires: datetime | None = None


class UserQueryResponse(BaseModel):
    users: list[UserResponse]
    count: int


class UserDirectoryEntry(BaseModel):
    """Who a user is, as any signed-in user may learn it to add them as a
    member. Deliberately not their role or ban state."""

    id: str
    email: str
    name: str | None = None


class UserDirectoryResponse(BaseModel):
    users: list[UserDirectoryEntry]
    count: int


def _row_to_response(row) -> UserResponse:
    return UserResponse(
        id=row["id"],
        email=row["email"],
        name=row["name"],
        image=row["image"],
        email_verified=row["email_verified"],
        role=row["role"],
        banned=row["banned"],
        ban_reason=row["ban_reason"],
        ban_expires=row["ban_expires"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.post("/user", response_model=UserResponse, status_code=201)
async def create_user(
    request: Request,
    body: UserCreateRequest,
    _caller: JWTClaims = Depends(require_service_principal),
) -> UserResponse:
    """Create or upsert a user. A new row is stored as ``user``; an existing
    row keeps its role, which only role resolution writes."""
    pool = get_db_pool(request)

    row = await pool.fetchrow(
        """
        INSERT INTO users (id, email, name, image, email_verified, banned, ban_reason, ban_expires)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        ON CONFLICT (email) DO UPDATE SET
            name = COALESCE(EXCLUDED.name, users.name),
            image = COALESCE(EXCLUDED.image, users.image),
            email_verified = EXCLUDED.email_verified,
            banned = EXCLUDED.banned,
            ban_reason = EXCLUDED.ban_reason,
            ban_expires = EXCLUDED.ban_expires,
            updated_at = NOW()
        RETURNING *
        """,
        body.id,
        body.email,
        body.name,
        body.image,
        body.email_verified,
        body.banned,
        body.ban_reason,
        body.ban_expires,
    )

    actual_id = row["id"]
    logger.info(f"User created/upserted: {body.email} (id={actual_id})")

    # ensure_personal_workspace() is the only personal-workspace creator: its
    # per-owner advisory lock is what keeps concurrent first calls to one.
    workspace_store = getattr(request.app.state, "workspace_store", None)
    if workspace_store:
        ws_id, created = await workspace_store.ensure_personal_workspace(actual_id)
        if created:
            logger.info(
                f"Auto-provisioned personal workspace {ws_id} for user {actual_id}"
            )

    return _row_to_response(row)


@router.get("/user/{user_id}", response_model=UserResponse)
async def get_user(
    request: Request,
    user_id: str,
    _caller: JWTClaims = Depends(require_service_principal),
) -> UserResponse:
    """Get a user by ID."""
    pool = get_db_pool(request)

    row = await pool.fetchrow("SELECT * FROM users WHERE id = $1", user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")

    return _row_to_response(row)


@router.get("/user", response_model=UserQueryResponse)
async def list_users(
    request: Request,
    email: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    _caller: JWTClaims = Depends(require_service_principal),
) -> UserQueryResponse:
    """List full user rows for the UI's auth adapter, by exact email or newest
    first. Any other caller searches ``GET /users/search``.

    - `email`: exact match on email address
    """
    pool = get_db_pool(request)

    if email:
        row = await pool.fetchrow("SELECT * FROM users WHERE email = $1", email)
        rows = [row] if row else []
    else:
        rows = await pool.fetch(
            "SELECT * FROM users ORDER BY created_at DESC LIMIT $1",
            limit,
        )

    return UserQueryResponse(
        users=[_row_to_response(r) for r in rows],
        count=len(rows),
    )


@router.get("/users/search", response_model=UserDirectoryResponse)
async def search_users(
    request: Request,
    q: str = Query(max_length=DIRECTORY_QUERY_MAX_LENGTH),
    limit: int = Query(default=20, ge=1, le=100),
    _caller: str = Depends(get_current_user),
) -> UserDirectoryResponse:
    """Search the user directory by email or name, to add a member.

    The one user-store route open to any signed-in principal: the members view
    searches it with the user's own token. It writes nothing and returns only
    ``UserDirectoryEntry`` fields.

    Args:
        request: The incoming request, for the database pool.
        q: A case-insensitive substring of the email or name, at least
            ``DIRECTORY_QUERY_MIN_LENGTH`` characters once trimmed.
        limit: The most entries to return.
        _caller: Any signed-in principal.

    Returns:
        The matching users, ordered by email.

    Raises:
        HTTPException: 422 the query is shorter than the minimum.
    """
    query = q.strip()
    if len(query) < DIRECTORY_QUERY_MIN_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"q must be at least {DIRECTORY_QUERY_MIN_LENGTH} characters",
        )
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = await get_db_pool(request).fetch(
        """SELECT id, email, name
           FROM users
           WHERE email ILIKE $1 OR name ILIKE $1
           ORDER BY email ASC
           LIMIT $2""",
        f"%{escaped}%",
        limit,
    )
    return UserDirectoryResponse(
        users=[
            UserDirectoryEntry(id=r["id"], email=r["email"], name=r["name"])
            for r in rows
        ],
        count=len(rows),
    )


@router.patch("/user/{user_id}", response_model=UserResponse)
async def update_user(
    request: Request,
    user_id: str,
    body: UserUpdateRequest,
    _caller: JWTClaims = Depends(require_service_principal),
) -> UserResponse:
    """Update a user."""
    pool = get_db_pool(request)

    fields = body.model_dump(exclude_unset=True)
    query, params = build_patch_query(
        "users", _UPDATABLE_COLUMNS, "id", user_id, fields
    )
    if not query:
        raise HTTPException(status_code=400, detail="No fields to update")

    row = await pool.fetchrow(query, *params)

    if row is None:
        raise HTTPException(status_code=404, detail="User not found")

    return _row_to_response(row)


@router.get("/user/{user_id}/logout")
async def get_logout_info(
    request: Request,
    user_id: str,
    _caller: JWTClaims = Depends(require_service_principal),
) -> dict:
    """Get the ID token for provider logout (id_token_hint).

    Returns the decrypted id_token needed to construct a provider logout URL.
    This is a scoped endpoint — only the id_token is returned.
    """
    pool = get_db_pool(request)
    encryption = getattr(request.app.state, "token_encryption", None)

    row = await pool.fetchrow(
        """SELECT id_token FROM accounts
           WHERE user_id = $1 AND id_token IS NOT NULL
           ORDER BY updated_at DESC LIMIT 1""",
        user_id,
    )
    if row is None or not row["id_token"]:
        raise HTTPException(status_code=404, detail="No ID token found")

    id_token = row["id_token"]
    if encryption:
        id_token = encryption.decrypt(id_token)

    return {"id_token": id_token}


@router.delete("/user/{user_id}", status_code=204)
async def delete_user(
    request: Request,
    user_id: str,
    _caller: JWTClaims = Depends(require_service_principal),
) -> None:
    """Delete a user (cascades to accounts and sessions)."""
    pool = get_db_pool(request)
    await pool.execute("DELETE FROM users WHERE id = $1", user_id)
    logger.info(f"User deleted: {user_id}")
