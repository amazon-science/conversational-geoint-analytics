"""Where the platform release is stamped on what roots-mlops-training creates.

The release is the commit the platform was deployed from (FANGORN_RELEASE).
Training Jobs and InferenceServices carry it as an annotation, and the MLflow
runs a training Job starts carry it as a tag.
"""

from __future__ import annotations

RELEASE_ANNOTATION = "fangorn.dev/release"
RELEASE_RUN_TAG = "fangorn.release"
