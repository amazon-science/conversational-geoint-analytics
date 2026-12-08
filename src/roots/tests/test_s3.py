"""Tests for the shared strict S3 URI splitter."""

import pytest

from fangorn.roots.core import parse_s3_uri


class TestParseS3Uri:
    """Tests for S3 URI parsing."""

    def test_bucket_and_key(self):
        bucket, key = parse_s3_uri("s3://my-bucket/xylem/ws-1/upload/doc.pdf")
        assert bucket == "my-bucket"
        assert key == "xylem/ws-1/upload/doc.pdf"

    def test_single_segment_key(self):
        assert parse_s3_uri("s3://bucket/key.pdf") == ("bucket", "key.pdf")

    def test_trailing_slash_is_kept_in_the_key(self):
        """This splitter is for object keys, so it does not normalize.

        The lenient prefix parser in fangorn.roots.mlops.training strips trailing slashes
        because it builds ``f"{prefix}/{name}"``. Doing that here would
        silently rewrite an object key, which is the exact drift the shared
        module exists to stop — so a trailing slash is preserved verbatim
        rather than quietly trimmed.
        """
        assert parse_s3_uri("s3://bucket/prefix/") == ("bucket", "prefix/")

    @pytest.mark.parametrize(
        "uri",
        [
            "https://example.com/doc.pdf",
            "s3:/bucket/key",
            "bucket/key",
            "",
        ],
    )
    def test_rejects_a_non_s3_uri(self, uri):
        with pytest.raises(ValueError, match="Not an S3 URI"):
            parse_s3_uri(uri)

    @pytest.mark.parametrize(
        "uri",
        [
            "s3://bucket-only",
            "s3://bucket-only/",
            "s3://",
            "s3:///key-no-bucket",
        ],
    )
    def test_rejects_a_missing_half(self, uri):
        """Neither half may be blank.

        Returning an empty Bucket or Key hands S3 a request that fails far
        from the real cause — two of the four pre-existing copies do exactly
        that, which is why this one raises.
        """
        with pytest.raises(ValueError, match="must include a bucket and a key"):
            parse_s3_uri(uri)
