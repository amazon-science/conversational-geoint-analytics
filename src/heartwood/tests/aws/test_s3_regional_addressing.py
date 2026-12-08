"""Every S3 client from the shared session signs the bucket's regional host.

botocore's default addressing signs ``https://<bucket>.s3.amazonaws.com/<key>``.
For a bucket outside us-east-1 that global name only resolves to the bucket's
region once S3's DNS has caught up — for a new bucket that takes hours — and
until then it answers 307 to the regional host. A browser PUT, an httpx client
or a predictor pod following that redirect either drops the body or breaks the
signature, so every presigned upload and download failed on a fresh
environment (a new review slot, a customer's first deploy in a new region).

The session fixes it once, for every caller: none of them passes anything.
Presigning is local signing, so these run offline against fake credentials.
"""

from urllib.parse import urlparse

import pytest
from aiobotocore.session import get_session
from botocore.config import Config

from fangorn.heartwood.aws import aws_client, get_aws_session
from fangorn.heartwood.aws import client as client_module

BUCKET = "fangorn-review-1-data"
KEY = "xylem/data/object.parquet"


@pytest.fixture
def deployment(monkeypatch):
    """A deployment in us-east-2 with static credentials and no S3 endpoint."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-2")
    for name in (
        "AWS_SESSION_TOKEN",
        "AWS_PROFILE",
        "AWS_REGION",
        "AWS_ENDPOINT_URL",
        "AWS_ENDPOINT_URL_S3",
    ):
        monkeypatch.delenv(name, raising=False)
    client_module._session = None
    yield monkeypatch
    client_module._session = None


async def _presigned_host(client_context) -> str:
    async with client_context as s3:
        url = await s3.generate_presigned_url(
            "put_object", Params={"Bucket": BUCKET, "Key": KEY}, ExpiresIn=60
        )
    return urlparse(url).netloc


class TestS3RegionalAddressing:
    async def test_aws_client_signs_the_deployment_regions_host(self, deployment):
        host = await _presigned_host(aws_client("s3"))

        assert host == f"{BUCKET}.s3.us-east-2.amazonaws.com"

    async def test_a_client_made_on_the_session_directly_gets_it_too(self, deployment):
        # Roots' predictor-dataset and MLOps artifact paths call
        # get_aws_session().create_client rather than aws_client.
        host = await _presigned_host(get_aws_session().create_client("s3"))

        assert host == f"{BUCKET}.s3.us-east-2.amazonaws.com"

    async def test_a_region_the_caller_names_wins(self, deployment):
        host = await _presigned_host(aws_client("s3", region_name="eu-west-1"))

        assert host == f"{BUCKET}.s3.eu-west-1.amazonaws.com"

    async def test_a_callers_own_config_keeps_its_settings(self, deployment):
        context = aws_client("s3", config=Config(read_timeout=5))

        async with context as s3:
            assert s3.meta.config.read_timeout == 5
            assert s3.meta.config.s3 == {"addressing_style": "virtual"}

    async def test_without_it_botocore_signs_the_global_host(self, deployment):
        # Pins the premise: a session without the default is what 307s.
        host = await _presigned_host(get_session().create_client("s3"))

        assert host == f"{BUCKET}.s3.amazonaws.com"

    @pytest.mark.parametrize("variable", ["AWS_ENDPOINT_URL_S3", "AWS_ENDPOINT_URL"])
    async def test_a_custom_endpoint_keeps_botocores_own_addressing(
        self, deployment, variable
    ):
        # MinIO and other S3-compatible endpoints are reached by path, not by a
        # bucket subdomain; forcing virtual-hosted addressing would break them.
        deployment.setenv(variable, "http://minio.local:9000")

        async with aws_client("s3") as s3:
            url = await s3.generate_presigned_url(
                "put_object", Params={"Bucket": BUCKET, "Key": KEY}, ExpiresIn=60
            )

        assert urlparse(url).netloc == "minio.local:9000"
        assert get_aws_session().get_default_client_config() is None
