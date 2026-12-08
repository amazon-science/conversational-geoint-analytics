"""S3 URI splitting, shared by every roots server that reads a location, and
the check for a missing object.

``s3://bucket/key`` splitting was reimplemented per server, and the copies
drifted exactly the way ``fangorn.roots.mlops.training.services.s3_uri`` warned they would:
some strip trailing slashes and some do not, some raise on a malformed URI
and some hand back an empty bucket for a caller to pass to S3 unnoticed.

This is the strict variant, for URIs naming a single **object**: a well-formed
URI must have both a bucket and a key, and anything else raises. It is
deliberately not the lenient prefix parser ``fangorn.roots.mlops.training`` needs — a key and a
key *prefix* are different things, and an empty prefix is legitimate where an
empty key never is.

Remaining copies to migrate here (follow-up, not this change):
``mlops/services/s3_uri.py``, ``spatial_analytics/services/artifacts.py``,
``common/storage/document.py``, ``common/storage/parquet.py``.
"""

from __future__ import annotations

from botocore.exceptions import ClientError

__all__ = ["is_missing_object", "parse_s3_uri"]

_SCHEME = "s3://"

# What S3 calls a missing key: ``head_object`` reports ``404`` or ``NotFound``,
# ``get_object`` ``NoSuchKey``.
_MISSING_CODES = frozenset({"404", "NotFound", "NoSuchKey"})


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split an ``s3://bucket/key`` URI into (bucket, key).

    Args:
        uri: S3 URI naming a single object.

    Returns:
        Tuple of (bucket, key).

    Raises:
        ValueError: If the URI is not a well-formed S3 URI with both a
            bucket and a non-empty key. Rejecting rather than returning a
            blank half matters: a caller that passes an empty Bucket or Key
            to S3 gets a confusing API error far from the real cause.
    """
    if not uri.startswith(_SCHEME):
        raise ValueError(f"Not an S3 URI: {uri!r}")
    bucket, _, key = uri[len(_SCHEME) :].partition("/")
    if not bucket or not key:
        raise ValueError(f"S3 URI must include a bucket and a key: {uri!r}")
    return bucket, key


def is_missing_object(error: ClientError) -> bool:
    """Whether an S3 call failed because the key holds no object.

    Args:
        error: The error the call raised.

    Returns:
        True for a missing key; False for any other failure, such as a 403.
    """
    return error.response.get("Error", {}).get("Code") in _MISSING_CODES
