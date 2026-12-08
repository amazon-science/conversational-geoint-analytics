"""Verification CRUD API.

Warden owns verification token storage (email verification codes, magic links).
Every route accepts only the UI's own IdP client (``require_service_principal``):
verification values are credentials, readable by the UI's adapter alone.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from fangorn.heartwood.logging import logger
from fangorn.warden.api.dependencies import get_db_pool, require_service_principal
from fangorn.warden.auth.jwt_validator import JWTClaims

router = APIRouter()


class VerificationCreateRequest(BaseModel):
    id: str = Field(description="Verification ID (nanoid)")
    identifier: str = Field(description="What is being verified (e.g., email address)")
    value: str = Field(description="Verification token/code")
    expires_at: datetime = Field(description="Expiry time")


class VerificationResponse(BaseModel):
    id: str
    identifier: str
    value: str
    expires_at: datetime
    created_at: datetime | None = None
    updated_at: datetime | None = None


class VerificationQueryResponse(BaseModel):
    verifications: list[VerificationResponse]
    count: int


def _row_to_response(row) -> VerificationResponse:
    return VerificationResponse(
        id=row["id"],
        identifier=row["identifier"],
        value=row["value"],
        expires_at=row["expires_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.post("/verification", response_model=VerificationResponse, status_code=201)
async def create_verification(
    request: Request,
    body: VerificationCreateRequest,
    _caller: JWTClaims = Depends(require_service_principal),
) -> VerificationResponse:
    """Create a verification token."""
    pool = get_db_pool(request)

    row = await pool.fetchrow(
        """
        INSERT INTO verifications (id, identifier, value, expires_at)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (id) DO UPDATE SET
            identifier = EXCLUDED.identifier,
            value = EXCLUDED.value,
            expires_at = EXCLUDED.expires_at,
            updated_at = NOW()
        RETURNING *
        """,
        body.id,
        body.identifier,
        body.value,
        body.expires_at,
    )

    logger.debug(f"Verification created for {body.identifier}")
    return _row_to_response(row)


@router.get("/verification/{verification_id}", response_model=VerificationResponse)
async def get_verification(
    request: Request,
    verification_id: str,
    _caller: JWTClaims = Depends(require_service_principal),
) -> VerificationResponse:
    """Get a verification by ID."""
    pool = get_db_pool(request)

    row = await pool.fetchrow(
        "SELECT * FROM verifications WHERE id = $1", verification_id
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Verification not found")

    return _row_to_response(row)


@router.get("/verification", response_model=VerificationQueryResponse)
async def list_verifications(
    request: Request,
    identifier: str | None = Query(default=None),
    _caller: JWTClaims = Depends(require_service_principal),
) -> VerificationQueryResponse:
    """List verifications, filterable by identifier."""
    pool = get_db_pool(request)

    if identifier:
        rows = await pool.fetch(
            "SELECT * FROM verifications WHERE identifier = $1 ORDER BY created_at DESC",
            identifier,
        )
    else:
        rows = await pool.fetch(
            "SELECT * FROM verifications ORDER BY created_at DESC LIMIT 100"
        )

    return VerificationQueryResponse(
        verifications=[_row_to_response(r) for r in rows],
        count=len(rows),
    )


@router.patch("/verification/{verification_id}", response_model=VerificationResponse)
async def update_verification(
    request: Request,
    verification_id: str,
    body: VerificationCreateRequest,
    _caller: JWTClaims = Depends(require_service_principal),
) -> VerificationResponse:
    """Update a verification."""
    pool = get_db_pool(request)

    row = await pool.fetchrow(
        """
        UPDATE verifications SET identifier = $1, value = $2, expires_at = $3, updated_at = NOW()
        WHERE id = $4 RETURNING *
        """,
        body.identifier,
        body.value,
        body.expires_at,
        verification_id,
    )

    if row is None:
        raise HTTPException(status_code=404, detail="Verification not found")

    return _row_to_response(row)


@router.delete("/verification/{verification_id}", status_code=204)
async def delete_verification(
    request: Request,
    verification_id: str,
    _caller: JWTClaims = Depends(require_service_principal),
) -> None:
    """Delete a verification by ID."""
    pool = get_db_pool(request)
    await pool.execute("DELETE FROM verifications WHERE id = $1", verification_id)


@router.delete("/verification", status_code=204)
async def delete_verifications_by_identifier(
    request: Request,
    identifier: str = Query(description="Delete all verifications for this identifier"),
    _caller: JWTClaims = Depends(require_service_principal),
) -> None:
    """Delete all verifications for an identifier."""
    pool = get_db_pool(request)
    await pool.execute("DELETE FROM verifications WHERE identifier = $1", identifier)
