"""First-party repositories follow global.imageRegistry.

install.sh pushes each first-party image to <registry>/fangorn-<env>-<name>, so
with global.imageRegistry set to <registry>/fangorn-<env> the chart needs no
repository of its own: an unset global.pythonRepository, uiRepository or
predictorRepository, and an unset sparkCompaction.image.repository, become
<imageRegistry>-<name>. A repository that is set still wins, which is how the
EKS deploy names its images.
"""

from __future__ import annotations

from helm_test_helpers import CHART_PATH, COMPONENTS_FILE
from render_invariants import images, render

_REGISTRY = "registry.example.com/fangorn-site"
_EVERY_FIRST_PARTY_IMAGE = {
    "features.mlops.enabled": "true",
    "mlops.enabled": "true",
    "features.streaming.enabled": "true",
    "sparkCompaction.enabled": "true",
    "sparkCompaction.tables": "db.t",
    "objectStorage.bucket": "bucket",
}


def _first_party_images(**values: str) -> dict[str, set[str]]:
    """Repositories in a render, by image name, as preflight's images() reads
    them: every `image:` and every `*_IMAGE` env value, the predictor image
    roots-mlops-training starts endpoints from among them. components.yaml supplies the
    Roots servers, roots-mlops-training among them."""
    docs = render(CHART_PATH, [COMPONENTS_FILE], {**_EVERY_FIRST_PARTY_IMAGE, **values})
    found: dict[str, set[str]] = {}
    for reference in images(docs):
        repository = reference.rsplit(":", 1)[0]
        for name in ("python", "ui", "predictor", "spark"):
            if repository.endswith(f"-{name}"):
                found.setdefault(name, set()).add(repository)
    return found


class TestFirstPartyRepositories:
    def test_the_registry_alone_names_every_first_party_image(self) -> None:
        assert _first_party_images(**{"global.imageRegistry": _REGISTRY}) == {
            name: {f"{_REGISTRY}-{name}"}
            for name in ("python", "ui", "predictor", "spark")
        }

    def test_a_set_repository_wins(self) -> None:
        found = _first_party_images(**{
            "global.imageRegistry": _REGISTRY,
            "global.pythonRepository": "other/fangorn-python",
            "global.uiRepository": "other/fangorn-ui",
            "global.predictorRepository": "other/fangorn-predictor",
            "sparkCompaction.image.repository": "other/fangorn-spark",
        })
        assert found == {
            name: {f"other/fangorn-{name}"}
            for name in ("python", "ui", "predictor", "spark")
        }

    def test_without_a_registry_the_chart_defaults_apply(self) -> None:
        found = _first_party_images(**{
            "global.predictorRepository": "p/fangorn-predictor"
        })
        assert found["python"] == {"fangorn-python"}
        assert found["ui"] == {"fangorn-ui"}
        assert found["spark"] == {"fangorn-spark"}
