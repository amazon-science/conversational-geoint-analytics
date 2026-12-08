"""Account CRUD API.

Warden owns OAuth provider account storage. Token fields (access_token,
refresh_token, id_token) are encrypted via KMS before storage whenever token
encryption is configured — which is every deployed environment
(WARDEN_TOKEN_ENCRYPTION_KEY_ARN set + WARDEN_REQUIRE_TOKEN_ENCRYPTION forcing
fail-closed startup); only local dev without a KMS key stores them plaintext.
Tokens are write-only — never returned in responses.

Every route accepts only the UI's own IdP client (``require_service_principal``),
the UI's Better-Auth backend. Role resolution is a side-effect of account
creation: when it writes an id_token, Warden verifies the token's signature
against the provider JWKS, resolves the platform role from its claims, and
updates the user. An interactive caller cannot reach the store at all.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from fangorn.heartwood.logging import logger
from fangorn.warden.api.dependencies import (
    build_patch_query,
    get_db_pool,
    get_token_encryption,
    require_service_principal,
)
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.infrastructure.encryption import TokenEncryption

_UPDATABLE_COLUMNS = frozenset({
    "access_token",
    "refresh_token",
    "id_token",
    "expires_at",
    "access_token_expires_at",
    "refresh_token_expires_at",
    "scope",
})

_READ_COLUMNS = (
    "id, account_id, provider_id, user_id, expires_at, "
    "access_token_expires_at, refresh_token_expires_at, scope, created_at, updated_at"
)

router = APIRouter()


class AccountCreateRequest(BaseModel):
    id: str = Field(description="Account ID (nanoid)")
    account_id: str = Field(description="Provider-specific account identifier")
    provider_id: str = Field(description="OAuth provider name")
    user_id: str = Field(description="Owner user ID")
    access_token: str | None = Field(default=None)
    refresh_token: str | None = Field(default=None)
    id_token: str | None = Field(default=None)
    expires_at: datetime | None = Field(default=None)
    access_token_expires_at: datetime | None = Field(default=None)
    refresh_token_expires_at: datetime | None = Field(default=None)
    scope: str | None = Field(default=None)


class AccountResponse(BaseModel):
    id: str
    account_id: str
    provider_id: str
    user_id: str
    expires_at: datetime | None = None
    access_token_expires_at: datetime | None = None
    refresh_token_expires_at: datetime | None = None
    scope: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AccountUpdateRequest(BaseModel):
    access_token: str | None = None
    refresh_token: str | None = None
    id_token: str | None = None
    expires_at: datetime | None = None
    access_token_expires_at: datetime | None = None
    refresh_token_expires_at: datetime | None = None
    scope: str | None = None


class AccountQueryResponse(BaseModel):
    accounts: list[AccountResponse]
    count: int


def _row_to_response(row) -> AccountResponse:
    return AccountResponse(
        id=row["id"],
        account_id=row["account_id"],
        provider_id=row["provider_id"],
        user_id=row["user_id"],
        expires_at=row["expires_at"],
        access_token_expires_at=row["access_token_expires_at"],
        refresh_token_expires_at=row["refresh_token_expires_at"],
        scope=row["scope"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


async def _resolve_role_from_token(
    request: Request, user_id: str, provider_id: str, id_token_plaintext: str
) -> None:
    """Resolve the platform role from a verified ID token and update the user.

    The id_token's signature is verified against the provider JWKS before its
    claims are trusted, so a forged or tampered token is rejected and no role
    change is made. Best-effort: logs a warning on failure and returns without
    raising, so account creation still succeeds.
    """
    role_mapper = getattr(request.app.state, "role_mapper", None)
    jwt_validator = getattr(request.app.state, "jwt_validator", None)
    if not role_mapper or jwt_validator is None:
        return

    try:
        payload = await jwt_validator.verify_raw_async(id_token_plaintext)
        provider = provider_id or "oidc"
        mapped_role = role_mapper.resolve(provider, payload)

        pool = getattr(request.app.state, "db_pool")
        await pool.execute(
            "UPDATE users SET role = $1, updated_at = NOW() WHERE id = $2",
            mapped_role,
            user_id,
        )
        logger.info(f"Role resolved for user {user_id}: {mapped_role}")
    except Exception as e:
        logger.warning(f"Role resolution failed for user {user_id}: {e}")


@router.post("/account", response_model=AccountResponse, status_code=201)
async def create_account(
    request: Request,
    body: AccountCreateRequest,
    _caller: JWTClaims = Depends(require_service_principal),
) -> AccountResponse:
    """Create an OAuth provider account.

    Role resolution — updating the owning user's platform role from the written
    id_token — is a privileged side-effect, reachable only by a service
    principal (the UI's Better-Auth backend, which writes real, provider-signed
    id_tokens during the OAuth callback); the token's signature is verified
    before any claim is trusted.
    """
    pool = get_db_pool(request)
    encryption = get_token_encryption(request)

    access_token = body.access_token
    refresh_token = body.refresh_token
    id_token = body.id_token

    if encryption:
        access_token = encryption.encrypt(access_token) if access_token else None
        refresh_token = encryption.encrypt(refresh_token) if refresh_token else None
        id_token = encryption.encrypt(id_token) if id_token else None

    row = await pool.fetchrow(
        """
        INSERT INTO accounts (id, account_id, provider_id, user_id, access_token, refresh_token,
                              id_token, expires_at, access_token_expires_at, refresh_token_expires_at, scope)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
        ON CONFLICT (id) DO UPDATE SET
            access_token = EXCLUDED.access_token,
            refresh_token = EXCLUDED.refresh_token,
            id_token = EXCLUDED.id_token,
            expires_at = EXCLUDED.expires_at,
            access_token_expires_at = EXCLUDED.access_token_expires_at,
            refresh_token_expires_at = EXCLUDED.refresh_token_expires_at,
            scope = EXCLUDED.scope,
            updated_at = NOW()
        RETURNING *
        """,
        body.id,
        body.account_id,
        body.provider_id,
        body.user_id,
        access_token,
        refresh_token,
        id_token,
        body.expires_at,
        body.access_token_expires_at,
        body.refresh_token_expires_at,
        body.scope,
    )

    logger.info(f"Account created for user {body.user_id} provider {body.provider_id}")

    if body.id_token:
        await _resolve_role_from_token(
            request, body.user_id, body.provider_id, body.id_token
        )

    return _row_to_response(row)


@router.get("/account/{account_id}", response_model=AccountResponse)
async def get_account(
    request: Request,
    account_id: str,
    _caller: JWTClaims = Depends(require_service_principal),
) -> AccountResponse:
    """Get an account by ID."""
    pool = get_db_pool(request)

    row = await pool.fetchrow(
        f"SELECT {_READ_COLUMNS} FROM accounts WHERE id = $1",  # nosec B608
        account_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Account not found")

    return _row_to_response(row)


@router.get("/account", response_model=AccountQueryResponse)
async def list_accounts(
    request: Request,
    user_id: str | None = Query(default=None),
    provider_id: str | None = Query(default=None),
    account_id: str | None = Query(default=None, alias="account_id"),
    _caller: JWTClaims = Depends(require_service_principal),
) -> AccountQueryResponse:
    """List accounts, filterable by user_id or provider_id+account_id."""
    pool = get_db_pool(request)

    if provider_id and account_id:
        rows = await pool.fetch(
            f"SELECT {_READ_COLUMNS} FROM accounts WHERE provider_id = $1 AND account_id = $2",  # nosec B608
            provider_id,
            account_id,
        )
    elif user_id:
        rows = await pool.fetch(
            f"SELECT {_READ_COLUMNS} FROM accounts WHERE user_id = $1 ORDER BY created_at DESC",  # nosec B608
            user_id,
        )
    else:
        rows = await pool.fetch(
            f"SELECT {_READ_COLUMNS} FROM accounts ORDER BY created_at DESC LIMIT 100"  # nosec B608
        )

    return AccountQueryResponse(
        accounts=[_row_to_response(r) for r in rows],
        count=len(rows),
    )


@router.patch("/account/{account_id}", response_model=AccountResponse)
async def update_account(
    request: Request,
    account_id: str,
    body: AccountUpdateRequest,
    _caller: JWTClaims = Depends(require_service_principal),
) -> AccountResponse:
    """Update an account (e.g., token refresh)."""
    pool = get_db_pool(request)
    encryption = get_token_encryption(request)

    fields = body.model_dump(exclude_unset=True)
    if encryption:
        for token_field in TokenEncryption.TOKEN_FIELDS:
            if token_field in fields and fields[token_field] is not None:
                fields[token_field] = encryption.encrypt(fields[token_field])

    query, params = build_patch_query(
        "accounts", _UPDATABLE_COLUMNS, "id", account_id, fields
    )
    if not query:
        raise HTTPException(status_code=400, detail="No fields to update")

    row = await pool.fetchrow(query, *params)

    if row is None:
        raise HTTPException(status_code=404, detail="Account not found")

    return _row_to_response(row)


@router.delete("/account/{account_id}", status_code=204)
async def delete_account(
    request: Request,
    account_id: str,
    _caller: JWTClaims = Depends(require_service_principal),
) -> None:
    """Delete an account by ID."""
    pool = get_db_pool(request)
    await pool.execute("DELETE FROM accounts WHERE id = $1", account_id)


@router.delete("/account", status_code=204)
async def delete_accounts_by_user(
    request: Request,
    user_id: str = Query(description="Delete all accounts for this user"),
    _caller: JWTClaims = Depends(require_service_principal),
) -> None:
    """Delete all accounts for a user."""
    pool = get_db_pool(request)
    result = await pool.execute("DELETE FROM accounts WHERE user_id = $1", user_id)
    logger.info(f"Deleted accounts for user {user_id}: {result}")
