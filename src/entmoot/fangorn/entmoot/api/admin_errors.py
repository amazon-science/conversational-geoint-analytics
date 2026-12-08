"""Map revisioned admin, skill, context block and base prompt errors to HTTP."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException, status

from fangorn.entmoot.application.skills import UnknownSdkScopeError
from fangorn.entmoot.application.system_prompt import InvalidPromptTemplateError
from fangorn.entmoot.domain.content_limits import ContentTooLargeError
from fangorn.entmoot.domain.interfaces.context_block_store import (
    ContextBlockNotFoundError,
)
from fangorn.entmoot.domain.interfaces.skill_store import (
    BuiltinSkillError,
    SkillAlreadyExistsError,
    SkillNotFoundError,
)
from fangorn.entmoot.domain.interfaces.workspace_skill_store import (
    WorkspaceSkillLimitError,
)
from fangorn.entmoot.domain.revisions import RevisionConflictError
from fangorn.heartwood.logging import logger


def revision_conflict(error: RevisionConflictError) -> HTTPException:
    """The 409 every revisioned admin write returns for a stale revision.

    The detail carries ``current_revision`` so a client can tell a stale edit
    from the other 409s (a name clash, an origin the operation forbids).
    """
    return HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "message": str(error),
            "expected_revision": error.expected,
            "current_revision": error.actual,
        },
    )


def log_admin_write(write: str, actor: str | None, **subject: object) -> None:
    """Record one successful platform-wide admin write: what, on what, by whom.

    These writes change the prompt for every chat in every workspace, and a
    delete or reset leaves no row behind, so this line is the record.
    """
    logger.info("Admin write", write=write, principal_id=actor, **subject)


@contextmanager
def http_errors(write: str, actor: str | None, **subject: object) -> Iterator[None]:
    """Translate the agent-context services' errors for one admin write.

    A stale revision is logged at warning level with the write, its subject
    and the actor, as the LLM policy route logs its conflicts.

    Raises:
        HTTPException: 404 not found; 409 for a name clash, a stale revision,
            or an operation the skill's origin forbids; 422 for content over a
            size limit, an unknown SDK scope, or a template that cannot render.
    """
    try:
        yield
    except (SkillNotFoundError, ContextBlockNotFoundError) as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"Not found: {e}") from e
    except RevisionConflictError as e:
        logger.warning(
            "Admin write conflicted",
            write=write,
            principal_id=actor,
            expected_revision=e.expected,
            actual_revision=e.actual,
            **subject,
        )
        raise revision_conflict(e) from e
    except SkillAlreadyExistsError as e:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=f"Skill already exists: {e}"
        ) from e
    except BuiltinSkillError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e
    except (
        ContentTooLargeError,
        InvalidPromptTemplateError,
        UnknownSdkScopeError,
    ) as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e


@contextmanager
def workspace_skill_errors(
    write: str, actor: str | None, **subject: object
) -> Iterator[None]:
    """Translate a workspace skill write's errors, as ``http_errors`` does.

    The two refusals particular to a workspace carry a ``code`` so a client can
    tell them from the shared 409 and 422s.

    Raises:
        HTTPException: as ``http_errors``, but a taken name is 409
            ``SKILL_NAME_TAKEN`` and a workspace at its cap 422
            ``WORKSPACE_SKILL_LIMIT``.
    """
    with http_errors(write, actor, **subject):
        try:
            yield
        except SkillAlreadyExistsError as e:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail={
                    "code": "SKILL_NAME_TAKEN",
                    "message": f"A skill with this name already exists: {e}",
                },
            ) from e
        except WorkspaceSkillLimitError as e:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"code": "WORKSPACE_SKILL_LIMIT", "message": str(e)},
            ) from e


@contextmanager
def builtin_agent_errors() -> Iterator[None]:
    """Fail loudly when the stored base prompt override no longer renders.

    A save renders the override, but a branch it did not take then can fail
    later; every chat would then break, so the error is logged and names the
    fix.

    Raises:
        HTTPException: 503 ``SYSTEM_PROMPT_INVALID``.
    """
    try:
        yield
    except InvalidPromptTemplateError as e:
        logger.error("The base prompt override does not render", error=str(e))
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "SYSTEM_PROMPT_INVALID",
                "message": (
                    f"The platform base prompt override does not render ({e}). "
                    "Fix or reset it in Admin → System Prompt."
                ),
            },
        ) from e


__all__ = [
    "builtin_agent_errors",
    "http_errors",
    "log_admin_write",
    "revision_conflict",
    "workspace_skill_errors",
]
