"""Tests for ``ModelLoader``'s S3 artifact download."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from fangorn.roots.mlops.training.services import model_loader
from fangorn.roots.mlops.training.services.model_loader import ModelLoader


class _StubS3:
    """Lists keys the way S3 does: ``Prefix`` is a plain string prefix."""

    def __init__(self, keys: list[str]) -> None:
        self._keys = keys
        self.prefixes: list[str] = []

    def get_paginator(self, operation: str) -> _StubS3:
        assert operation == "list_objects_v2"
        return self

    async def paginate(self, **kwargs: Any) -> AsyncIterator[dict]:
        prefix = kwargs["Prefix"]
        self.prefixes.append(prefix)
        yield {"Contents": [{"Key": k} for k in self._keys if k.startswith(prefix)]}


@pytest.fixture
def downloaded(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    keys: list[str] = []

    async def fake_download(_s3: Any, *, bucket: str, key: str, path: str) -> None:
        keys.append(key)
        Path(path).write_bytes(b"x")

    monkeypatch.setattr(model_loader, "download_to_path", fake_download)
    return keys


def _install_s3(monkeypatch: pytest.MonkeyPatch, keys: list[str]) -> _StubS3:
    stub = _StubS3(keys)

    @asynccontextmanager
    async def fake_client(_service: str) -> AsyncIterator[_StubS3]:
        yield stub

    monkeypatch.setattr(model_loader, "aws_client", fake_client)
    return stub


class TestDownloadS3Prefix:
    def test_ignores_objects_under_a_sibling_prefix(
        self,
        monkeypatch: pytest.MonkeyPatch,
        downloaded: list[str],
        tmp_path: Path,
    ) -> None:
        """``.../m-1`` must not pull in ``.../m-10/...``."""
        stub = _install_s3(
            monkeypatch,
            ["models/m-1/MLmodel", "models/m-10/MLmodel", "models/m-10/model.pkl"],
        )

        asyncio.run(
            ModelLoader()._download_s3_prefix("bucket", "models/m-1", str(tmp_path))
        )

        assert downloaded == ["models/m-1/MLmodel"]
        assert stub.prefixes == ["models/m-1/"]
        assert sorted(p.name for p in tmp_path.iterdir()) == ["MLmodel"]

    def test_skips_directory_marker_keys(
        self,
        monkeypatch: pytest.MonkeyPatch,
        downloaded: list[str],
        tmp_path: Path,
    ) -> None:
        _install_s3(
            monkeypatch,
            ["models/m-1/", "models/m-1/model/", "models/m-1/model/model.pkl"],
        )

        asyncio.run(
            ModelLoader()._download_s3_prefix("bucket", "models/m-1", str(tmp_path))
        )

        assert downloaded == ["models/m-1/model/model.pkl"]
        assert (tmp_path / "model" / "model.pkl").is_file()
