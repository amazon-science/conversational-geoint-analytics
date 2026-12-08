"""A fresh local cluster can start every pod the local deploy renders.

The local overlay sets `global.imagePullPolicy: Never` because `make build`
imports the platform's own images straight into k3s. A third-party image under
that policy is never pulled, so its pod sits in ErrImageNeverPull on any cluster
that has not happened to import it by hand.
"""

from __future__ import annotations

import yaml
from helm_test_helpers import (
    CLUSTERS_DIR,
    find_manifest,
    never_pulled_foreign_images,
    render_local_env,
)


def _local_values() -> dict:
    return yaml.safe_load((CLUSTERS_DIR / "local" / "values.yaml").read_text())


def _built_repositories() -> set[str]:
    image_globals = _local_values()["global"]
    return {
        image_globals["pythonRepository"],
        image_globals["predictorRepository"],
        image_globals["uiRepository"],
    }


_GATEWAY_ON = {"litellm": {"enabled": True}, "ollama": {"enabled": True}}


class TestLocalImagesArePullable:
    def test_only_locally_built_images_skip_the_pull(self) -> None:
        manifests = render_local_env()

        assert never_pulled_foreign_images(manifests, _built_repositories()) == []

    def test_the_local_build_is_still_never_pulled(self) -> None:
        manifests = render_local_env()

        never_pulled = never_pulled_foreign_images(manifests, set())

        image_globals = _local_values()["global"]
        assert {image.rsplit(":", 1)[0] for image in never_pulled} == {
            image_globals["pythonRepository"],
            image_globals["uiRepository"],
        }

    def test_the_opt_in_llm_gateway_images_are_pullable(self) -> None:
        # Off in clusters/local; a developer who opts in must not get a
        # third-party image that k3s is told never to pull.
        manifests = render_local_env(_GATEWAY_ON)

        assert never_pulled_foreign_images(manifests, _built_repositories()) == []

    def test_an_overlay_can_still_set_a_third_party_pull_policy(self) -> None:
        manifests = render_local_env({
            **_GATEWAY_ON,
            "ollama": {"enabled": True, "image": {"pullPolicy": "Always"}},
        })

        ollama = find_manifest(manifests, "Deployment", "ollama")
        container = ollama["spec"]["template"]["spec"]["containers"][0]
        assert container["imagePullPolicy"] == "Always"
