"""Every log line the platform writes is scrubbed of credentials."""

import importlib
import json
import logging

import pytest

from fangorn.heartwood.observability.logger import logger
from fangorn.heartwood.observability.redaction import REDACTED, redact, redact_value

JWT = (
    "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1c2VyLTEiLCJ3YXJkZW46aW50ZXJhY3RpdmUiOnRydWV9"
    ".c2lnbmF0dXJlLWJ5dGVz"
)
ACCESS_KEY = "ASIAABCDEFGHIJKLMNOP"
LOGGER_MODULE = importlib.import_module("fangorn.heartwood.observability.logger")
PRESIGNED = (
    "PUT https://bucket.s3.amazonaws.com/replies/x.json"
    f"?AWSAccessKeyId={ACCESS_KEY}&Signature=mzBwdf%2FQRf%3D"
    "&x-amz-security-token=IQoJb3JpZ2luX2VjEA8a&content-type=application%2Fjson"
)


@pytest.fixture
def json_format(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(LOGGER_MODULE, "LOG_FORMAT", "json")


@pytest.fixture
def dev_format(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(LOGGER_MODULE, "LOG_FORMAT", "dev")


class TestRedact:
    @pytest.mark.parametrize(
        ("text", "secret"),
        [
            (f"BYPASS_REFUSED 403 TOKEN={JWT} END", JWT),
            (f"Authorization: Bearer {JWT[:30]}abc", JWT[:30]),
            ("headers={'authorization': 'Basic dXNlcjpwYXNz'}", "dXNlcjpwYXNz"),
            (PRESIGNED, "mzBwdf%2FQRf%3D"),
            (PRESIGNED, "IQoJb3JpZ2luX2VjEA8a"),
            (PRESIGNED, ACCESS_KEY),
            ('{"api_key": "sk-live-123456"}', "sk-live-123456"),
            ("connect password=hunter2 host=db", "hunter2"),
            ("refresh_token=r-abcdef&x=1", "r-abcdef"),
            ("github_token=ghp_abcdef123", "ghp_abcdef123"),
            ('{"csrf-token": "c-998877"}', "c-998877"),
            ("Cookie: a=first; sid=s-445566", "s-445566"),
            ('{"set-cookie": "sid=s-1; Path=/; HttpOnly"}', "s-1"),
        ],
    )
    def test_removes_the_credential(self, text: str, secret: str) -> None:
        scrubbed = redact(text)

        assert secret not in scrubbed
        assert REDACTED in scrubbed

    @pytest.mark.parametrize(
        "text",
        [
            "max_tokens=4096 temperature=0.2",
            "Script run FAILED script_id=s-1 execution_id=e-1",
            "HTTP Request: POST http://fangorn-xylem:8000/api/v1/gateway 403",
        ],
    )
    def test_leaves_ordinary_text_alone(self, text: str) -> None:
        assert redact(text) == text

    def test_is_idempotent(self) -> None:
        once = redact(PRESIGNED)

        assert redact(once) == once

    def test_secret_named_keys_are_replaced_in_nested_values(self) -> None:
        scrubbed = redact_value({
            "headers": {"X-Api-Key": "k-1", "accept": "json"},
            "github_token": "ghp_1",
            "args": [JWT, 3],
            "pair": (f"Bearer {JWT}", 4),
        })

        assert scrubbed == {
            "headers": {"X-Api-Key": REDACTED, "accept": "json"},
            "github_token": REDACTED,
            "args": [REDACTED, 3],
            "pair": [f"Bearer {REDACTED}", 4],
        }


class TestLogSinks:
    def test_dev_line_scrubs_message_extra_and_traceback(
        self, dev_format: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        try:
            raise RuntimeError(f"BYPASS_REFUSED 403 TOKEN={JWT} END")
        except RuntimeError:
            logger.exception(f"Script failed: {JWT}", error=f"Bearer {JWT}")

        written = capsys.readouterr().err
        assert "BYPASS_REFUSED" in written
        assert "eyJ" not in written

    def test_json_line_scrubs_message_extra_and_traceback(
        self, json_format: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        try:
            raise RuntimeError(f"TOKEN={JWT}")
        except RuntimeError:
            logger.exception(PRESIGNED, password="hunter2", detail={"token": "t1"})

        written = capsys.readouterr().err
        record = json.loads(written.strip().splitlines()[-1])
        assert "eyJ" not in written
        assert "hunter2" not in written
        assert ACCESS_KEY not in written
        assert record["extra"]["detail"] == {"token": REDACTED}

    def test_httpx_request_line_scrubs_a_presigned_url(
        self, json_format: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        logging.getLogger("httpx").info('HTTP Request: %s "HTTP/1.1 200 OK"', PRESIGNED)

        written = capsys.readouterr().err
        assert "HTTP Request" in written
        assert "mzBwdf" not in written
        assert "IQoJb3JpZ2luX2VjEA8a" not in written
        assert ACCESS_KEY not in written
