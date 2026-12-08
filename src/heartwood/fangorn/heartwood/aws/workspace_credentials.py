"""Per-workspace AWS credentials for reading workspace data.

Every pod that reads workspace data runs as the platform role, which can read
the whole data bucket. With ``FANGORN_STORAGE_SCOPED_CREDENTIALS`` on, readers
use credentials from :class:`WorkspaceCredentialProvider` instead:

- ``assume-role`` (``FANGORN_STORAGE_READER_ROLE_ARN`` set): the platform role
  assumes the workspace reader role with the session tags ``workspace_id`` and
  ``workspace_ns``. The role grants ``s3:GetObject`` and ``s3:ListBucket`` on
  that workspace's three key layouts only, so S3 refuses every other key.
- ``local`` (no ARN, local k3s only): the process's own credentials. Readers
  take the same code path, but only the application checks bound them.

Both tags are derived here from the workspace id and never taken from a
caller: IAM pins each tag's shape but cannot tie the two together, so a
caller-chosen ``workspace_ns`` could pair one workspace's files with another's
Iceberg tables.

Credentials are cached per workspace and shared by everyone in it, refreshed
at 80% of their lifetime, and fetched once however many requests ask at the
same time.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from enum import StrEnum
from typing import Any

from fangorn.heartwood.aws.client import aws_client, get_aws_session
from fangorn.heartwood.aws.scoped_credentials import ScopedCredentials
from fangorn.heartwood.aws.storage_config import StorageCredentialsConfig
from fangorn.heartwood.exceptions import ScopedStorageUnavailableError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.workspace_layout import (
    WORKSPACE_ID_PATTERN,
    workspace_namespace,
)

__all__ = [
    "CredentialSource",
    "WorkspaceCredentialProvider",
    "get_workspace_credential_provider",
    "reset_workspace_credential_provider",
    "get_workspace_credentials",
    "workspace_s3_client",
]

# Fraction of a credential's lifetime after which it is fetched again, so a
# read that starts just before expiry still finishes on valid credentials.
_REFRESH_FRACTION = 0.8

# Local credentials carry no expiry we can trust (env keys never expire, an
# instance profile rotates on its own); re-read them this often.
_LOCAL_REFRESH_SECONDS = 300.0

# STS caps a session tag value at 256 characters; refuse longer ids up front
# rather than let AssumeRole reject them.
_TAG_VALUE_MAX = 256

# RoleSessionName: [\w+=,.@-]{2,64}. Workspace ids are ``ws-`` + [A-Za-z0-9-].
_SESSION_NAME_PREFIX = "fangorn-"
_SESSION_NAME_MAX = 64

TAG_WORKSPACE_ID = "workspace_id"
TAG_WORKSPACE_NS = "workspace_ns"


class CredentialSource(StrEnum):
    """Where workspace credentials come from."""

    ASSUME_ROLE = "assume-role"
    LOCAL = "local"


class _CacheEntry:
    """Cached credentials plus the wall-clock time they are next refreshed."""

    __slots__ = ("credentials", "refresh_at")

    def __init__(self, credentials: ScopedCredentials, refresh_at: float) -> None:
        self.credentials = credentials
        self.refresh_at = refresh_at


class WorkspaceCredentialProvider:
    """Issues and caches read credentials for one workspace at a time.

    Args:
        source: Where credentials come from.
        role_arn: The workspace reader role (required for ``assume-role``).
        session_seconds: Reader session lifetime (900–3600).
        clock: Wall-clock seconds, injectable for tests.
    """

    def __init__(
        self,
        *,
        source: CredentialSource,
        role_arn: str | None = None,
        session_seconds: int = 3600,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if source is CredentialSource.ASSUME_ROLE and not role_arn:
            raise ScopedStorageUnavailableError(
                "assume-role credentials need FANGORN_STORAGE_READER_ROLE_ARN"
            )
        self.source = source
        self._role_arn = role_arn
        self._session_seconds = session_seconds
        self._clock = clock
        self._cache: dict[str, _CacheEntry] = {}
        self._locks: dict[tuple[int, str], asyncio.Lock] = {}

    async def get(self, workspace_id: str) -> ScopedCredentials:
        """Credentials that can read ``workspace_id``'s data.

        Args:
            workspace_id: The caller's active workspace, from the request
                context Warden returned.

        Returns:
            Cached credentials if fresh, otherwise newly issued ones.

        Raises:
            ValueError: If the workspace id is not a valid id.
            ScopedStorageUnavailableError: If credentials cannot be issued.
        """
        if (
            not isinstance(workspace_id, str)
            or len(workspace_id) > _TAG_VALUE_MAX
            or not WORKSPACE_ID_PATTERN.fullmatch(workspace_id)
        ):
            raise ValueError("Invalid workspace id")

        entry = self._fresh(workspace_id)
        if entry is not None:
            return entry.credentials

        async with self._lock_for(workspace_id):
            # Another request may have refreshed while this one waited.
            entry = self._fresh(workspace_id)
            if entry is not None:
                return entry.credentials
            credentials, refresh_at = await self._issue(workspace_id)
            self._prune()
            self._cache[workspace_id] = _CacheEntry(credentials, refresh_at)
            return credentials

    def _fresh(self, workspace_id: str) -> _CacheEntry | None:
        entry = self._cache.get(workspace_id)
        if entry is not None and self._clock() < entry.refresh_at:
            return entry
        return None

    def _prune(self) -> None:
        now = self._clock()
        for ws in [ws for ws, e in self._cache.items() if e.refresh_at <= now]:
            del self._cache[ws]
        # A lock is only needed while someone holds it or its entry is cached;
        # drop the rest so the map doesn't grow with every workspace ever seen.
        # An unheld asyncio.Lock has no waiters, so removing it is safe.
        for key in [
            key
            for key, lock in self._locks.items()
            if key[1] not in self._cache and not lock.locked()
        ]:
            del self._locks[key]

    def _lock_for(self, workspace_id: str) -> asyncio.Lock:
        # asyncio.Lock binds to the loop it is first awaited on; key by loop so
        # a second loop (a worker thread, a test) never awaits a foreign lock.
        key = (id(asyncio.get_running_loop()), workspace_id)
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    async def _issue(self, workspace_id: str) -> tuple[ScopedCredentials, float]:
        if self.source is CredentialSource.LOCAL:
            return await self._issue_local(workspace_id)
        return await self._issue_assumed(workspace_id)

    async def _issue_assumed(
        self, workspace_id: str
    ) -> tuple[ScopedCredentials, float]:
        session_name = (_SESSION_NAME_PREFIX + workspace_id)[:_SESSION_NAME_MAX]
        issued_at = self._clock()
        try:
            async with aws_client("sts") as sts:
                response = await sts.assume_role(
                    RoleArn=self._role_arn,
                    RoleSessionName=session_name,
                    DurationSeconds=self._session_seconds,
                    Tags=[
                        {"Key": TAG_WORKSPACE_ID, "Value": workspace_id},
                        {
                            "Key": TAG_WORKSPACE_NS,
                            "Value": workspace_namespace(workspace_id),
                        },
                    ],
                )
        except Exception as e:
            raise ScopedStorageUnavailableError(
                f"AssumeRole for {workspace_id} failed: {type(e).__name__}"
            ) from e

        raw = response["Credentials"]
        expiration: datetime = raw["Expiration"]
        lifetime = max(expiration.timestamp() - issued_at, 0.0)
        credentials = ScopedCredentials(
            workspace_id=workspace_id,
            access_key_id=raw["AccessKeyId"],
            secret_access_key=raw["SecretAccessKey"],
            session_token=raw["SessionToken"],
            expiration=expiration,
            is_scoped=True,
        )
        logger.debug(
            "Issued workspace reader credentials",
            workspace_id=workspace_id,
            expires_in_s=round(lifetime),
        )
        return credentials, issued_at + lifetime * _REFRESH_FRACTION

    async def _issue_local(self, workspace_id: str) -> tuple[ScopedCredentials, float]:
        resolved = await get_aws_session().get_credentials()
        if resolved is None:
            raise ScopedStorageUnavailableError("No local AWS credentials resolved")
        frozen = await resolved.get_frozen_credentials()
        credentials = ScopedCredentials(
            workspace_id=workspace_id,
            access_key_id=frozen.access_key,
            secret_access_key=frozen.secret_key,
            session_token=frozen.token,
            is_scoped=False,
        )
        return credentials, self._clock() + _LOCAL_REFRESH_SECONDS


_provider: WorkspaceCredentialProvider | None = None
_provider_resolved = False


def _resolve_source(config: StorageCredentialsConfig) -> CredentialSource:
    if config.reader_role_arn:
        return CredentialSource.ASSUME_ROLE
    if not config.allow_local_credentials:
        raise ScopedStorageUnavailableError(
            "FANGORN_STORAGE_SCOPED_CREDENTIALS is on but "
            "FANGORN_STORAGE_READER_ROLE_ARN is unset; only a local deployment "
            "may read with its own credentials"
        )
    return CredentialSource.LOCAL


def get_workspace_credential_provider() -> WorkspaceCredentialProvider | None:
    """The process-wide provider, or None when scoped credentials are off.

    Reads :class:`StorageCredentialsConfig` once.

    Raises:
        ScopedStorageUnavailableError: If the flag is on but no valid
            credential source is configured.
    """
    global _provider, _provider_resolved
    if not _provider_resolved:
        config = StorageCredentialsConfig()
        if config.scoped_credentials:
            source = _resolve_source(config)
            _provider = WorkspaceCredentialProvider(
                source=source,
                role_arn=config.reader_role_arn,
                session_seconds=config.session_seconds,
            )
            logger.info("Workspace-scoped storage credentials on", source=source)
        _provider_resolved = True
    return _provider


def reset_workspace_credential_provider(
    provider: WorkspaceCredentialProvider | None = None,
) -> None:
    """Replace the process-wide provider (tests), or forget it (``None``).

    Args:
        provider: The provider to install. With ``None`` the next call to
            :func:`get_workspace_credential_provider` re-reads the config.
    """
    global _provider, _provider_resolved
    _provider = provider
    _provider_resolved = provider is not None


async def get_workspace_credentials(
    workspace_id: str | None,
) -> ScopedCredentials | None:
    """Read credentials for a workspace, or None when scoped credentials are off.

    Args:
        workspace_id: The caller's active workspace.

    Returns:
        The workspace's credentials, or None if the flag is off (readers then
        use the platform role, as before).

    Raises:
        ScopedStorageUnavailableError: If the flag is on and there is no
            workspace, or credentials cannot be issued. Readers fail closed.
    """
    provider = get_workspace_credential_provider()
    if provider is None:
        return None
    if not workspace_id:
        raise ScopedStorageUnavailableError(
            "Reading workspace data needs an active workspace"
        )
    return await provider.get(workspace_id)


@asynccontextmanager
async def workspace_s3_client(
    workspace_id: str | None, **client_kwargs: Any
) -> AsyncIterator[Any]:
    """An S3 client for reading one workspace's data.

    With scoped credentials off this is ``aws_client("s3")`` (the platform
    role). With them on, the client signs with the workspace's credentials,
    which can only read; write with :func:`fangorn.heartwood.aws.aws_client`.

    Usage::

        async with workspace_s3_client(ctx.workspace_id) as s3:
            obj = await s3.get_object(Bucket=bucket, Key=key)

    Args:
        workspace_id: The caller's active workspace.
        **client_kwargs: Forwarded to the client constructor.

    Yields:
        An async S3 client.
    """
    credentials = await get_workspace_credentials(workspace_id)
    if credentials is not None:
        client_kwargs = {**client_kwargs, **credentials.boto_kwargs()}
    async with aws_client("s3", **client_kwargs) as s3:
        yield s3
