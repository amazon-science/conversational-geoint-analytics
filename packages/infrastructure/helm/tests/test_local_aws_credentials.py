"""Local k3s pods start whether the aws-credentials Secret holds keys or not.

`make aws-secret` / `make refresh-creds` (scripts/push-aws-credentials.sh) fill
that Secret with static keys for a CLI profile or `.env`, and with only the
region for the EC2 instance role, which each pod's SDK then fetches from the
instance metadata service itself. The local deploy renders one pod spec for
both, so the promises are about that render:

- every static key a container reads comes from the Secret through an optional
  reference to the key of the same name, so a region-only Secret starts every
  pod and leaves no key in any container's environment;
- the containers that read the keys read all three, Xylem among them, so a
  static source still reaches them.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from helm_test_helpers import render_local_env

SECRET = "aws-credentials"
STATIC_KEYS = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"}


def _containers(node: object, owner: str) -> Iterator[tuple[str, dict]]:
    """Every mapping under `node` with an `env` list, as (`owner`, container)."""
    if isinstance(node, dict):
        if isinstance(node.get("env"), list):
            yield owner, node
        for value in node.values():
            yield from _containers(value, owner)
    elif isinstance(node, list):
        for item in node:
            yield from _containers(item, owner)


@pytest.fixture(scope="module")
def key_readers() -> dict[str, list[dict]]:
    """`<kind>/<name>:<container>` -> its env entries for the static keys."""
    readers: dict[str, list[dict]] = {}
    for doc in render_local_env():
        owner = f"{doc['kind']}/{doc['metadata']['name']}"
        for where, container in _containers(doc, owner):
            entries = [e for e in container["env"] if e["name"] in STATIC_KEYS]
            if entries:
                readers[f"{where}:{container.get('name')}"] = entries
    return readers


class TestARegionOnlySecretStartsEveryPod:
    def test_every_static_key_is_an_optional_reference_to_the_secret(
        self, key_readers: dict[str, list[dict]]
    ) -> None:
        wanted = {"name": SECRET, "optional": True}
        required = [
            f"{where}:{entry['name']}"
            for where, entries in key_readers.items()
            for entry in entries
            if entry.get("valueFrom", {}).get("secretKeyRef")
            != {**wanted, "key": entry["name"]}
        ]
        assert not required, required


class TestAStaticSourceStillReachesThePods:
    def test_each_reader_reads_all_three_keys(
        self, key_readers: dict[str, list[dict]]
    ) -> None:
        partial = {
            where: names
            for where, entries in key_readers.items()
            if (names := {e["name"] for e in entries}) != STATIC_KEYS
        }
        assert not partial, partial

    def test_xylem_reads_them(self, key_readers: dict[str, list[dict]]) -> None:
        assert any(
            where.startswith("Deployment/fangorn-xylem:") for where in key_readers
        )
