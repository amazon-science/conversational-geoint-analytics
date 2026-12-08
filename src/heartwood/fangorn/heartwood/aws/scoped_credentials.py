"""Short-lived AWS credentials that can read one workspace's data.

Issued by :class:`fangorn.heartwood.aws.workspace_credentials.WorkspaceCredentialProvider`
and handed to every reader of workspace data: aiobotocore S3 clients, DuckDB
secrets, PyArrow and PyIceberg file IO.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class ScopedCredentials(BaseModel):
    """AWS credentials bound to one workspace.

    Under ``assume-role`` they are a reader-role session tagged with the
    workspace, so S3 itself refuses anything outside its three key layouts.
    Under ``local`` they are the process's own credentials, and only the
    application checks bound what they can read.

    Attributes:
        workspace_id: The workspace the credentials were issued for.
        access_key_id: AWS access key id.
        secret_access_key: AWS secret access key.
        session_token: AWS session token, if the credentials are temporary.
        expiration: When the credentials expire, if known.
        is_scoped: True when S3 enforces the workspace boundary (``assume-role``).
    """

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    workspace_id: str
    access_key_id: str
    secret_access_key: SecretStr
    session_token: SecretStr | None = None
    expiration: datetime | None = None
    is_scoped: bool = Field(default=True)

    def __repr__(self) -> str:
        """Name the workspace and source only; never the key material."""
        return (
            f"ScopedCredentials(workspace_id={self.workspace_id!r}, "
            f"is_scoped={self.is_scoped}, expiration={self.expiration!r})"
        )

    __str__ = __repr__

    def boto_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for an aiobotocore ``create_client`` call."""
        kwargs: dict[str, Any] = {
            "aws_access_key_id": self.access_key_id,
            "aws_secret_access_key": self.secret_access_key.get_secret_value(),
        }
        if self.session_token is not None:
            kwargs["aws_session_token"] = self.session_token.get_secret_value()
        return kwargs

    def pyarrow_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for ``pyarrow.fs.S3FileSystem``."""
        kwargs: dict[str, Any] = {
            "access_key": self.access_key_id,
            "secret_key": self.secret_access_key.get_secret_value(),
        }
        if self.session_token is not None:
            kwargs["session_token"] = self.session_token.get_secret_value()
        return kwargs

    def pyiceberg_properties(self) -> dict[str, str]:
        """PyIceberg ``FileIO`` properties carrying these credentials."""
        props = {
            "s3.access-key-id": self.access_key_id,
            "s3.secret-access-key": self.secret_access_key.get_secret_value(),
        }
        if self.session_token is not None:
            props["s3.session-token"] = self.session_token.get_secret_value()
        return props
