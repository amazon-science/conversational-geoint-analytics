"""What a training Job is given to read, and the holdout it writes."""

from __future__ import annotations

from pydantic import BaseModel, Field

# Every MLflow run a training Job starts carries the dataset under this prefix.
DATASET_RUN_TAG_PREFIX = "fangorn.dataset."


class TrainingDataset(BaseModel):
    """The dataset a training Job reads, as Train found it at submission."""

    id: str | None = Field(default=None, description="Catalogue dataset id")
    location: str = Field(description="s3:// location the Job reads")
    objects: int = Field(description="Objects the Job reads")
    bytes: int = Field(description="Their total size")
    manifest_sha256: str = Field(
        description="SHA-256 of the manifest listing every object"
    )
    manifest_uri: str = Field(description="s3:// URI of the stored manifest")

    def run_tags(self) -> dict[str, str]:
        """The ``fangorn.dataset.*`` MLflow run tags naming this dataset."""
        return {
            f"{DATASET_RUN_TAG_PREFIX}{key}": str(value)
            for key, value in self.model_dump().items()
            if value is not None
        }


class TrainingHoldout(BaseModel):
    """The held-out rows a training Job wrote, which it scored its model on."""

    location: str = Field(description="s3:// URI of the parquet file")
    bytes: int = Field(description="Its size")
