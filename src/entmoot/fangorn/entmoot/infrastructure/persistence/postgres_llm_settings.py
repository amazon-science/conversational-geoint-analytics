"""PostgreSQL persistence for the singleton platform LLM settings.

The platform has exactly one routing policy, stored in a one-row ``llm_settings``
table and revisioned for optimistic concurrency. Every mutation appends a full
snapshot to ``llm_settings_history`` so the policy's evolution stays auditable
independently of the live row.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import asyncpg

from fangorn.entmoot.domain.interfaces.llm_settings_store import RevisionConflictError
from fangorn.entmoot.domain.models.llm import (
    LLMSettings,
    LLMSettingsHistoryEntry,
    LLMSettingsUpdateRequest,
)


class PostgresLLMSettingsStore:
    """asyncpg-backed store for the singleton LLM policy and its audit history.

    One row in ``entmoot.llm_settings`` (id pinned to 1) holds the live policy;
    ``entmoot.llm_settings_history`` is an append-only log of every mutation.
    Updates use optimistic concurrency keyed on a monotonically increasing
    revision.
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Create the store.

        Args:
            pool: The process's shared entmoot pool (``search_path=entmoot``).
                The entrypoint that built it owns its lifecycle.
        """
        self._pool = pool

    def _ensure_pool(self) -> asyncpg.Pool:
        return self._pool

    async def get(self) -> LLMSettings:
        """Return the stored settings, or a default at revision 0 when unset."""
        async with self._ensure_pool().acquire() as conn:
            row = await conn.fetchrow("SELECT settings FROM llm_settings WHERE id = 1")
        if row is None:
            return LLMSettings()
        return LLMSettings.model_validate(row["settings"])

    async def update(
        self, request: LLMSettingsUpdateRequest, *, changed_by: str
    ) -> LLMSettings:
        """Apply a full-replacement update under optimistic concurrency.

        ``primary`` and ``fallbacks`` are full replacements — an omitted
        ``primary`` clears the chain (guarded by ``confirm_clear``).
        ``model_policy`` is retain-on-omit: an omitted (``None``) policy keeps
        the stored governance rules rather than clearing them.

        ``openai_gateway`` is retain-on-omit but NOT retain-on-null: an omitted
        field keeps the stored gateway, an explicit ``null`` clears it. Since
        both deserialize to ``None``, the two are distinguished via
        ``request.model_fields_set`` (which carries the keys actually present
        in the request body), not the value.

        Args:
            request: The replacement routing policy (see the retain-on-omit note
                above for ``model_policy``).
            changed_by: Identity credited with the change in the audit history.

        Returns:
            The newly persisted settings at the incremented revision.

        Raises:
            RevisionConflictError: If ``request.expected_revision`` does not
                match the stored revision.
        """
        async with self._ensure_pool().acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT settings, revision FROM llm_settings WHERE id = 1 FOR UPDATE"
            )
            if row is None:
                current_revision = 0
                current = LLMSettings()
            else:
                current_revision = row["revision"]
                current = LLMSettings.model_validate(row["settings"])

            if current_revision != request.expected_revision:
                raise RevisionConflictError(request.expected_revision, current_revision)

            if request.confirm_clear and request.primary is None:
                action = "clear"
            else:
                action = "update"

            new_revision = current_revision + 1
            settings = LLMSettings(
                primary=request.primary,
                fallbacks=request.fallbacks,
                model_policy=request.model_policy or current.model_policy,
                openai_gateway=(
                    request.openai_gateway
                    if "openai_gateway" in request.model_fields_set
                    else current.openai_gateway
                ),
                revision=new_revision,
                updated_at=datetime.now(UTC),
                updated_by=changed_by,
            )
            settings_json = settings.model_dump(mode="json")

            # Both statements below are static SQL literals; every value is bound
            # as an asyncpg positional parameter ($1/$2/$3), so it travels
            # separately from the statement text and is never parsed as SQL.
            # semgrep's asyncpg-sqli rule fires because a variable reaches
            # execute() — which is precisely how parameter binding works. There
            # is no interpolation or concatenation here to exploit.
            if row is None:
                status = await conn.execute(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                    """
                    INSERT INTO llm_settings (id, settings, revision, updated_by)
                    VALUES (1, $1::jsonb, $2, $3)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    settings_json,
                    new_revision,
                    changed_by,
                )
                if status.endswith(" 0"):
                    actual_revision = await conn.fetchval(
                        "SELECT revision FROM llm_settings WHERE id = 1"
                    )
                    raise RevisionConflictError(
                        request.expected_revision,
                        int(actual_revision),
                    )
            else:
                await conn.execute(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                    """
                    UPDATE llm_settings
                    SET settings = $1::jsonb,
                        revision = $2,
                        updated_at = NOW(),
                        updated_by = $3
                    WHERE id = 1
                    """,
                    settings_json,
                    new_revision,
                    changed_by,
                )
            await self._append_history(
                conn,
                revision=new_revision,
                settings_json=settings_json,
                action=action,
                changed_by=changed_by,
            )
            return settings

    async def history(
        self, *, limit: int, offset: int
    ) -> list[LLMSettingsHistoryEntry]:
        """Return audit history entries newest-first.

        Args:
            limit: Maximum number of entries to return.
            offset: Number of newest entries to skip.

        Returns:
            The requested page of history entries, ordered newest-first.
        """
        async with self._ensure_pool().acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, revision, settings, action, changed_by, changed_at
                FROM llm_settings_history
                ORDER BY id DESC
                LIMIT $1 OFFSET $2
                """,
                limit,
                offset,
            )
        return [self._parse_history(row) for row in rows]

    @staticmethod
    async def _append_history(
        conn: asyncpg.Connection,
        *,
        revision: int,
        settings_json: dict[str, Any],
        action: str,
        changed_by: str,
    ) -> None:
        await conn.execute(
            """
            INSERT INTO llm_settings_history (revision, settings, action, changed_by)
            VALUES ($1, $2::jsonb, $3, $4)
            """,
            revision,
            settings_json,
            action,
            changed_by,
        )

    @classmethod
    def _parse_history(cls, row: asyncpg.Record) -> LLMSettingsHistoryEntry:
        parsed = LLMSettings.model_validate(row["settings"])
        return LLMSettingsHistoryEntry(
            id=row["id"],
            revision=row["revision"],
            primary=parsed.primary,
            fallbacks=parsed.fallbacks,
            model_policy=parsed.model_policy,
            openai_gateway=parsed.openai_gateway,
            action=row["action"],
            changed_at=row["changed_at"],
            changed_by=row["changed_by"],
        )


__all__ = ["PostgresLLMSettingsStore"]
