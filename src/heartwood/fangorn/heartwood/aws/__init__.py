"""Shared async AWS client factory for Fangorn services.

The single seam through which services create async AWS clients. Import
:func:`aws_client` (or :func:`get_aws_session` where a session must be
injected) instead of importing an SDK wrapper directly — see
``heartwood/aws/client.py`` for why the seam exists.
"""

from fangorn.heartwood.aws.client import AwsSessionMetadata, aws_client, get_aws_session
from fangorn.heartwood.aws.s3 import download_to_path, multipart_upload_bytes
from fangorn.heartwood.aws.scoped_credentials import ScopedCredentials
from fangorn.heartwood.aws.storage_config import StorageCredentialsConfig
from fangorn.heartwood.aws.workspace_credentials import (
    CredentialSource,
    WorkspaceCredentialProvider,
    get_workspace_credential_provider,
    get_workspace_credentials,
    reset_workspace_credential_provider,
    workspace_s3_client,
)

__all__ = [
    "AwsSessionMetadata",
    "CredentialSource",
    "ScopedCredentials",
    "StorageCredentialsConfig",
    "WorkspaceCredentialProvider",
    "aws_client",
    "download_to_path",
    "get_aws_session",
    "get_workspace_credential_provider",
    "multipart_upload_bytes",
    "reset_workspace_credential_provider",
    "get_workspace_credentials",
    "workspace_s3_client",
]
