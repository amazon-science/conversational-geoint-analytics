"""What a capability version's provenance must hold before it can be published."""

from typing import Any

import pytest

from fangorn.roots.mlops.capabilities.provenance import (
    CapabilityProvenance,
    missing_fields,
)

MODEL_URI = "models:/ws-A__weather/2"


def _provenance(**overrides: Any) -> CapabilityProvenance:
    record: dict[str, Any] = {
        "artifacts": {"model": {"uri": "s3://b/models/m/", "model_uri": MODEL_URI}},
        "training": {
            "run_id": "run-2",
            "model_uri": MODEL_URI,
            "training_image": {"image": "train:1", "image_id": "sha256:t"},
            "environment": {
                "release": "abc123",
                "python_version": "3.13.18",
                "sklearn_version": "1.6.1",
                "packages_sha256": "f" * 64,
            },
            "dataset": {"id": "ds-1", "manifest_sha256": "d" * 64},
        },
        "serving_images": [
            {"container": "kserve-container", "image": "s:1", "image_id": "sha256:s"}
        ],
        "served_model_uri": MODEL_URI,
        "release": "abc123",
    }
    record.update(overrides)
    return CapabilityProvenance.model_validate(record)


class TestMissingFields:
    def test_a_complete_model_backed_record_is_publishable(self):
        assert missing_fields(_provenance()) == []

    def test_code_only_needs_its_digest_images_and_release(self):
        code_only = _provenance(
            artifacts={"code": {"uri": "s3://b/p/", "sha256": "c" * 64}},
            training=None,
        )

        assert missing_fields(code_only) == []

    @pytest.mark.parametrize(
        "overrides, missing",
        [
            ({"release": None}, ["release"]),
            ({"serving_images": []}, ["serving_images"]),
            (
                {"serving_images": [{"container": "c", "image": "s:1"}]},
                ["serving_images"],
            ),
            ({"artifacts": None}, ["artifacts"]),
            (
                {"artifacts": {"code": {"uri": "s3://b/p/"}}, "training": None},
                ["artifacts.code.sha256"],
            ),
            ({"training": None}, ["training"]),
            (
                {
                    "training": {
                        "run_id": "run-2",
                        "model_uri": MODEL_URI,
                        "environment": {"release": "abc123"},
                    }
                },
                [
                    "training.training_image.image_id",
                    "training.environment.python_version",
                    "training.environment.packages_sha256",
                    "training.dataset.manifest_sha256",
                ],
            ),
        ],
        ids=[
            "no-release",
            "no-serving-images",
            "image-without-digest",
            "no-artifacts",
            "code-without-digest",
            "model-without-training",
            "partial-training",
        ],
    )
    def test_names_each_missing_field(self, overrides, missing):
        assert missing_fields(_provenance(**overrides)) == missing

    def test_a_framework_without_scikit_learn_is_publishable(self):
        record = _provenance()
        environment = record.training.environment.model_copy(
            update={"sklearn_version": None}
        )
        record = record.model_copy(
            update={
                "training": record.training.model_copy(
                    update={"environment": environment}
                )
            }
        )

        assert missing_fields(record) == []

    @pytest.mark.parametrize(
        "served, missing",
        [
            (
                "models:/ws-A__weather/1",
                [
                    "artifacts.model.model_uri (not the model the endpoint serves)",
                    "training.model_uri (not the model the endpoint serves)",
                ],
            ),
            (None, ["served_model_uri"]),
        ],
        ids=["another-model", "unstamped-endpoint"],
    )
    def test_the_record_must_name_the_model_the_endpoint_serves(self, served, missing):
        assert missing_fields(_provenance(served_model_uri=served)) == missing

    def test_no_record_is_missing_everything(self):
        assert missing_fields(None) == ["provenance"]
