"""E2E test-seed API.

Mounted only when ``WARDEN_TEST_SEED_ENABLED`` is on (see ``create_app``), so
a real deployment has no such route at all. It exists because a provider's
test clients may carry no group claims for role resolution to map, and the
UI's E2E test seed must still give its users a stored role.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from fangorn.heartwood.logging import logger
from fangorn.warden.api.dependencies import get_db_pool, require_service_principal
from fangorn.warden.auth.jwt_validator import JWTClaims

router = APIRouter()


class SeededRoleRequest(BaseModel):
    role: Literal["admin", "user"] = Field(description="The stored role to seed")


class SeededRoleResponse(BaseModel):
    role: str


@router.put("/user/{user_id}/seeded-role", response_model=SeededRoleResponse)
async def seed_user_role(
    request: Request,
    user_id: str,
    body: SeededRoleRequest,
    _caller: JWTClaims = Depends(require_service_principal),
) -> SeededRoleResponse:
    """Seed an E2E test user's stored role, for the UI's test-seed endpoint.

    Args:
        request: The incoming request, for the database pool.
        user_id: The user whose role to seed.
        body: The role to store.
        _caller: The UI's own IdP client.

    Returns:
        The stored role.

    Raises:
        HTTPException: 404 no such user.
    """
    pool = get_db_pool(request)
    role = await pool.fetchval(
        "UPDATE users SET role = $1, updated_at = NOW() WHERE id = $2 RETURNING role",
        body.role,
        user_id,
    )
    if role is None:
        raise HTTPException(status_code=404, detail="User not found")
    logger.warning(f"Test seed: role {role} seeded for user {user_id}")
    return SeededRoleResponse(role=role)
