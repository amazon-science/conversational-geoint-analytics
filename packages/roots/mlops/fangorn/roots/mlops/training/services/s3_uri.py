"""S3 URI parsing shared by the MLOps service layer.

Several deploy-path modules need to turn an ``s3://bucket/key/prefix``
string into its parts. Keeping one implementation here avoids the
copies drifting apart (e.g. one stripping a trailing slash and another
not, which silently changes the object keys they build).
"""

from __future__ import annotations

from urllib.parse import urlparse


def split_s3_uri(uri: str) -> tuple[str, str]:
    """``s3://bucket/key/prefix`` -> ``(bucket, key_prefix)``.

    The key prefix has leading and trailing slashes stripped, so callers
    can join it with ``f"{prefix}/{name}"`` without doubling separators.
    A URI with no path yields an empty prefix.

    Args:
        uri: An ``s3://`` URI. Other schemes parse without error but
            yield whatever ``urlparse`` finds — callers that care must
            check the scheme themselves.

    Returns:
        Tuple of (bucket, key_prefix). Bucket is empty if the URI has no
        network location.
    """
    parsed = urlparse(uri)
    return parsed.netloc, parsed.path.lstrip("/").rstrip("/")
