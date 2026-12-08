"""Unit tests for sync-derived-versions.py.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

# Load the script by path (it has a hyphenated name that isn't a valid module).
_SCRIPT = Path(__file__).resolve().parents[1] / "sync-derived-versions.py"
_REPO_ROOT = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location("sync_derived_versions", _SCRIPT)
assert _spec is not None and _spec.loader is not None
sync = importlib.util.module_from_spec(_spec)
sys.modules["sync_derived_versions"] = sync
_spec.loader.exec_module(sync)


class TestMajorMinor:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("2.1.0", "2.1"),
            ("2.1", "2.1"),
            ("v2.1.0", "2.1"),
            ("4.0.2", "4.0"),
            ("10.20.300", "10.20"),
        ],
    )
    def test_common_shapes(self, raw, expected):
        assert sync.major_minor(raw) == expected

    def test_rejects_single_component(self):
        with pytest.raises(ValueError):
            sync.major_minor("42")


class TestExtractArg:
    def test_finds_arg(self):
        content = "ARG FOO=1.2.3\nARG BAR=x"
        assert sync.extract_arg(content, "FOO") == "1.2.3"
        assert sync.extract_arg(content, "BAR") == "x"

    def test_returns_none_when_missing(self):
        assert sync.extract_arg("ARG OTHER=1", "FOO") is None

    def test_matches_start_of_line_only(self):
        # Comment lines or nested occurrences should not match.
        content = "# ARG FOO=999\nARG FOO=1.0"
        assert sync.extract_arg(content, "FOO") == "1.0"


class TestSetArg:
    def test_rewrites_first_occurrence(self):
        content = "ARG FOO=1.0\nARG FOO\n"  # second is the cross-stage rebind
        out = sync.set_arg(content, "FOO", "2.0")
        assert out.splitlines()[0] == "ARG FOO=2.0"
        assert out.splitlines()[1] == "ARG FOO"

    def test_no_change_when_missing(self):
        content = "ARG BAR=1\n"
        assert sync.set_arg(content, "FOO", "9") == content


class TestSyncFlink:
    def test_derives_minor(self):
        content = "ARG FLINK_VERSION=2.1.0\nARG ICEBERG_FLINK_MINOR=2.0\n"
        new, changes = sync.sync_flink(content)
        assert "ICEBERG_FLINK_MINOR=2.1" in new
        assert len(changes) == 1
        assert "2.0" in changes[0] and "2.1" in changes[0]

    def test_noop_when_in_sync(self):
        content = "ARG FLINK_VERSION=2.0.1\nARG ICEBERG_FLINK_MINOR=2.0\n"
        new, changes = sync.sync_flink(content)
        assert new == content
        assert changes == []

    def test_missing_flink_raises(self):
        with pytest.raises(RuntimeError, match="FLINK_VERSION"):
            sync.sync_flink("ARG ICEBERG_FLINK_MINOR=2.0\n")


class TestSyncSpark:
    def test_derives_minor_and_scala(self):
        content = (
            "ARG SPARK_VERSION=4.1.0\n"
            "ARG SCALA_VERSION=2.13\n"
            "ARG ICEBERG_SPARK_MINOR=4.0\n"
        )
        new, changes = sync.sync_spark(content)
        assert "ICEBERG_SPARK_MINOR=4.1" in new
        assert "SCALA_VERSION=2.13" in new
        # Only the spark minor changed (scala stayed 2.13 across 4.0 -> 4.1).
        assert any("ICEBERG_SPARK_MINOR" in c for c in changes)

    def test_rewrites_scala_when_mapping_disagrees(self, monkeypatch):
        # Pretend Spark 4.0 now ships scala 3.3 to verify the SCALA_VERSION write path.
        monkeypatch.setitem(sync.SPARK_TO_SCALA, "4.0", "3.3")
        content = (
            "ARG SPARK_VERSION=4.0.2\n"
            "ARG SCALA_VERSION=2.13\n"
            "ARG ICEBERG_SPARK_MINOR=4.0\n"
        )
        new, changes = sync.sync_spark(content)
        assert "SCALA_VERSION=3.3" in new
        assert any("SCALA_VERSION" in c for c in changes)

    def test_unknown_spark_minor_raises(self):
        content = (
            "ARG SPARK_VERSION=9.9.0\n"
            "ARG SCALA_VERSION=2.13\n"
            "ARG ICEBERG_SPARK_MINOR=4.0\n"
        )
        with pytest.raises(RuntimeError, match="No Scala mapping"):
            sync.sync_spark(content)

    def test_missing_spark_raises(self):
        with pytest.raises(RuntimeError, match="SPARK_VERSION"):
            sync.sync_spark("ARG SCALA_VERSION=2.13\n")


class TestLoadOperatorVersions:
    def test_parses_env_file(self, tmp_path):
        f = tmp_path / "operator-versions.env"
        f.write_text(
            "# comment\n"
            "\n"
            "ENVOY_GATEWAY_VERSION=v1.7.0\n"
            "  SPARK_OPERATOR_VERSION=2.5.0  \n"
            "NOT_A_VERSION\n"
        )
        result = sync.load_operator_versions(f)
        assert result == {
            "ENVOY_GATEWAY_VERSION": "v1.7.0",
            "SPARK_OPERATOR_VERSION": "2.5.0",
        }


class TestSyncObservabilityValues:
    YAML = """\
otelCollector:
  enabled: true
  image:
    repository: otel/opentelemetry-collector
    tag: "0.150.0"
    pullPolicy: IfNotPresent

tempo:
  enabled: true
  image:
    repository: grafana/tempo
    tag: "2.9.0"
    pullPolicy: IfNotPresent

grafana:
  enabled: true
  image:
    repository: grafana/grafana
    tag: "13.0.1"
    pullPolicy: IfNotPresent

adotCollector:
  enabled: false
  image:
    registry: public.ecr.aws
    repository: aws-observability/aws-otel-collector
    tag: "v0.48.0"
    pullPolicy: IfNotPresent
"""

    def test_rewrites_tag_when_different(self):
        versions = {"GRAFANA_IMAGE_VERSION": "13.0.4"}
        new, changes = sync.sync_values_yaml(
            self.YAML, versions, sync.OPERATOR_ENV_TO_VALUES_YAML
        )
        assert 'tag: "13.0.4"' in new
        assert 'tag: "13.0.1"' not in new
        assert len(changes) == 1
        assert "grafana.image.tag" in changes[0]
        assert "13.0.1" in changes[0]
        assert "13.0.4" in changes[0]

    def test_noop_when_in_sync(self):
        versions = {"GRAFANA_IMAGE_VERSION": "13.0.1"}
        new, changes = sync.sync_values_yaml(
            self.YAML, versions, sync.OPERATOR_ENV_TO_VALUES_YAML
        )
        assert new == self.YAML
        assert changes == []

    def test_missing_env_var_skipped(self):
        new, changes = sync.sync_values_yaml(
            self.YAML, {}, sync.OPERATOR_ENV_TO_VALUES_YAML
        )
        assert new == self.YAML
        assert changes == []

    def test_only_targeted_section_tag_is_rewritten(self):
        """Section anchoring: bumping adotCollector must not touch tempo's tag even
        though both sections have a ``tag:`` field at the same indentation level."""
        versions = {
            "ADOT_COLLECTOR_IMAGE_VERSION": "v0.50.0",
            "GRAFANA_TEMPO_IMAGE_VERSION": "2.10.5",
        }
        new, changes = sync.sync_values_yaml(
            self.YAML, versions, sync.OPERATOR_ENV_TO_VALUES_YAML
        )
        assert 'tag: "v0.50.0"' in new  # adotCollector updated
        assert 'tag: "2.10.5"' in new  # tempo updated
        assert 'tag: "v0.48.0"' not in new  # old adotCollector tag gone
        assert 'tag: "2.9.0"' not in new  # old tempo tag gone
        assert 'tag: "13.0.1"' in new  # grafana untouched (not in versions)
        assert len(changes) == 2

    def test_multiple_bumps_in_one_call(self):
        versions = {
            "OTEL_COLLECTOR_IMAGE_VERSION": "0.153.0",
            "GRAFANA_TEMPO_IMAGE_VERSION": "2.10.5",
            "GRAFANA_IMAGE_VERSION": "13.0.4",
            "ADOT_COLLECTOR_IMAGE_VERSION": "v0.48.0",  # same → no change
        }
        new, changes = sync.sync_values_yaml(
            self.YAML, versions, sync.OPERATOR_ENV_TO_VALUES_YAML
        )
        assert len(changes) == 3  # adot already matches, so 3 not 4
        assert 'tag: "0.153.0"' in new
        assert 'tag: "2.10.5"' in new
        assert 'tag: "13.0.4"' in new

    def test_the_fluent_bit_cr_tag_is_synced_from_its_pin(self):
        """The FluentBit CR's tag is a values.yaml copy of
        FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION, for a direct `helm install`
        from a bundle (helm-deploy-observability.sh still sets it). The old
        aws-for-fluent-bit mapping stays gone rather than retargeted."""
        mapped = sync.OPERATOR_ENV_TO_VALUES_YAML
        assert "FLUENT_BIT_IMAGE_VERSION" not in mapped
        assert mapped["FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION"] == (
            "fluentBit.image.tag",
            False,
        )
        values = (
            _SCRIPT.parents[1] / "helm" / "observability" / "values.yaml"
        ).read_text()
        new, changes = sync.sync_values_yaml(
            values, {"FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION": "9.9.9"}, mapped
        )
        assert len(changes) == 1
        assert yaml.safe_load(new)["fluentBit"]["image"]["tag"] == "9.9.9"


class TestSyncFangornValues:
    YAML = """\
database:
  host: postgres
  port: 5432

dbInit:
  enabled: false
  kubectlTag: "1.33.12"
  postgresTag: "17-alpine"
  dbmateTag: "2.33.0"

xylem:
  image:
    tag: "unrelated"
"""

    def test_rewrites_each_dbinit_tag(self):
        versions = {
            "KUBECTL_VERSION": "1.37.0",
            "POSTGRES_VERSION": "17-alpine",  # same → no change
            "DBMATE_VERSION": "2.35.1",
        }
        new, changes = sync.sync_values_yaml(
            self.YAML, versions, sync.FANGORN_ENV_TO_VALUES_YAML
        )
        assert 'kubectlTag: "1.37.0"' in new
        assert 'dbmateTag: "2.35.1"' in new
        assert 'postgresTag: "17-alpine"' in new
        assert 'tag: "unrelated"' in new
        assert len(changes) == 2
        assert any("dbInit.kubectlTag" in c for c in changes)
        assert any("dbInit.dbmateTag" in c for c in changes)

    def test_key_is_taken_from_dotted_path(self):
        """The rewritten key is the last dotted component, not a hardcoded ``tag``."""
        versions = {"DBMATE_VERSION": "9.9.9"}
        new, _ = sync.sync_values_yaml(
            self.YAML, versions, sync.FANGORN_ENV_TO_VALUES_YAML
        )
        assert 'dbmateTag: "9.9.9"' in new
        assert 'kubectlTag: "1.33.12"' in new

    def test_mapping_matches_helm_deploy_overrides(self):
        """Where helm-deploy-fangorn.sh --sets a synced key, it does so from the
        same var on both its code paths, so a scripted deploy and a standalone
        render agree on where each tag comes from. A key it does not set comes
        from the chart default alone."""
        script = (_SCRIPT.parent / "helm-deploy-fangorn.sh").read_text()
        for env_var, (dotted, _) in sync.FANGORN_ENV_TO_VALUES_YAML.items():
            hits = script.count(f'--set "{dotted}=${{{env_var}}}"')
            if env_var in sync.REBUILT_IMAGE_FOR_ENV:
                # A rebuilt image: its ship tag on AWS, the upstream tag that
                # `make build-third-party` replaces on a local k3s.
                name = sync.REBUILT_IMAGE_FOR_ENV[env_var]
                assert hits == 1, (dotted, hits)
                assert script.count(f'--set "{dotted}=') == 2, dotted
                assert f'"$(image_ship_tag {name})"' in script, name
                continue
            assert hits == 2, (
                f"{dotted} is synced from {env_var} but helm-deploy-fangorn.sh "
                f"--sets it from that variable {hits} time(s), expected 2"
            )


class TestSyncGatewayValues:
    def test_rewrites_the_proxy_tag(self):
        yaml_text = (
            "envoyProxy:\n  replicas: 1\n  repository: envoyproxy/envoy\n"
            '  tag: "distroless-v1.0.0"\n'
        )
        new, changes = sync.sync_values_yaml(
            yaml_text,
            {"ENVOY_PROXY_IMAGE_VERSION": "distroless-v1.38.0"},
            sync.GATEWAY_ENV_TO_VALUES_YAML,
        )
        assert 'tag: "distroless-v1.38.0"' in new
        assert len(changes) == 1


class TestSyncCustomResourceOperandTags:
    """The Keycloak CR's, each CNPG Cluster's and the ValkeyCluster's tag: the
    chart defaults a direct `helm install` derives the operand images from."""

    @pytest.mark.parametrize(
        ("values", "mapping"),
        [
            ("auth", "AUTH_ENV_TO_VALUES_YAML"),
            ("fangorn-data", "DATA_ENV_TO_VALUES_YAML"),
        ],
    )
    def test_each_tag_is_rewritten_in_the_real_values(self, values, mapping):
        path = _SCRIPT.parents[1] / "helm" / values / "values.yaml"
        table = getattr(sync, mapping)
        bumped = {var: f"9.9.9-{var.lower()}" for var in table}
        new, changes = sync.sync_values_yaml(path.read_text(), bumped, table)
        assert len(changes) == len(table), changes
        loaded = yaml.safe_load(new)
        for var, (dotted, _strip) in table.items():
            node = loaded
            for key in dotted.split("."):
                node = node[key]
            assert node == bumped[var], dotted

    @pytest.mark.parametrize(
        ("values", "mapping"),
        [
            ("auth", "AUTH_ENV_TO_VALUES_YAML"),
            ("fangorn-data", "DATA_ENV_TO_VALUES_YAML"),
        ],
    )
    def test_the_shipped_tags_are_the_pins(self, values, mapping, monkeypatch):
        """The pins, as ship tags for an image Fangorn rebuilds (Keycloak)."""
        monkeypatch.chdir(_SCRIPT.parents[3])
        path = _SCRIPT.parents[1] / "helm" / values / "values.yaml"
        versions = sync.with_ship_tags(
            sync.load_operator_versions(sync.OPERATOR_VERSIONS_ENV)
        )
        _, changes = sync.sync_values_yaml(
            path.read_text(), versions, getattr(sync, mapping)
        )
        assert changes == []


_FLUENT_CHART_YAML = """\
annotations:
  artifacthub.io/changes: |-
    - kind: changed
      description: "Bumped fluent-operator to v3.11."
    appVersion: 9.9.9
apiVersion: v2
appVersion: 3.11.0
name: fluent-operator
version: 4.4.0
"""

# Shaped like the real chart's values: an operator image whose tag is empty
# (it defaults to appVersion), a block scalar that contains a decoy `tag:`, and
# the fluentbit.image.tag the FluentBit CR runs.
_FLUENT_VALUES_YAML = """\
operator:
  image:
    registry: ghcr.io
    repository: fluent/fluent-operator/fluent-operator
    tag: ""
  annotations: |
    image:
      tag: decoy
fluentbit:
  enable: true
  image:
    registry: ghcr.io
    repository: fluent/fluent-operator/fluent-bit
    # -- Fluent Bit image tag
    tag: "5.2.0"
  tolerations:
    - tag: listed
"""

_ENV = """\
FLUENT_OPERATOR_VERSION=4.4.0
# derived by sync-derived-versions.py from chart fluent-operator 4.3.0 appVersion: 3.10.0
FLUENT_OPERATOR_IMAGE_VERSION=3.10.0
# derived by sync-derived-versions.py from chart fluent-operator 4.3.0 fluentbit.image.tag: 5.1.0
FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION=5.1.0
CNPG_VERSION=0.29.1
# derived by sync-derived-versions.py from chart cloudnative-pg 0.29.1 appVersion: 1.30.1
CNPG_OPERATOR_IMAGE_VERSION=1.30.1
OTEL_OPERATOR_VERSION=0.126.2
# derived by sync-derived-versions.py from chart opentelemetry-operator 0.126.2 appVersion: 0.161.0
OTEL_OPERATOR_IMAGE_VERSION=0.161.0
ENVOY_GATEWAY_VERSION=v1.9.3
# derived by sync-derived-versions.py from chart gateway-helm v1.9.3 DefaultEnvoyProxyImage: distroless-v1.39.5
ENVOY_PROXY_IMAGE_VERSION=distroless-v1.39.5
"""

_MANIFEST = """\
# name|type|source|version
fluent-operator|https|https://charts.example|${FLUENT_OPERATOR_VERSION}
cloudnative-pg|oci|oci://ghcr.example/charts/cnpg|${CNPG_VERSION}
opentelemetry-operator|oci|oci://ghcr.example/charts/otel|${OTEL_OPERATOR_VERSION}
gateway-helm|oci|oci://docker.example/envoyproxy/gateway-helm|${ENVOY_GATEWAY_VERSION}
"""

_DERIVED = {
    "FLUENT_OPERATOR_IMAGE_VERSION": ("fluent-operator", "appVersion"),
    "FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION": (
        "fluent-operator",
        "fluentbit.image.tag",
    ),
    "CNPG_OPERATOR_IMAGE_VERSION": ("cloudnative-pg", "appVersion"),
    "OTEL_OPERATOR_IMAGE_VERSION": ("opentelemetry-operator", "appVersion"),
}


class TestYqScalar:
    """Chart fields are read with the real mikefarah yq the fangorn-dev image
    ships (CI's unit-tests image), not a hand-rolled YAML subset."""

    def test_reads_a_top_level_key(self):
        assert sync.yq_scalar(_FLUENT_CHART_YAML, "appVersion") == "3.11.0"

    def test_reads_a_nested_key_past_block_scalars_and_list_items(self):
        assert sync.yq_scalar(_FLUENT_VALUES_YAML, "fluentbit.image.tag") == "5.2.0"

    def test_an_empty_value_is_empty_not_missing(self):
        assert sync.yq_scalar(_FLUENT_VALUES_YAML, "operator.image.tag") == ""

    def test_a_missing_path_is_none(self):
        assert sync.yq_scalar(_FLUENT_VALUES_YAML, "fluentbit.image.digest") is None

    def test_a_scalar_is_read_as_written(self):
        """An unquoted `1.30` is a float to a YAML loader; the pin must keep
        the chart's text."""
        assert sync.yq_scalar("appVersion: 1.30\n", "appVersion") == "1.30"

    @pytest.mark.parametrize(
        "content",
        ["tag: null\n", "tag:\n", "tag: {a: 1}\n", "tag: [1]\n"],
    )
    def test_a_null_or_collection_is_none(self, content):
        assert sync.yq_scalar(content, "tag") is None

    def test_a_key_yq_would_parse_as_an_operator_is_read(self):
        assert sync.yq_scalar("a-b:\n  c: x\n", "a-b.c") == "x"

    def test_a_missing_yq_fails_clearly(self, monkeypatch):
        monkeypatch.setattr(sync.shutil, "which", lambda _name: None)
        with pytest.raises(RuntimeError, match="yq is not on PATH"):
            sync.yq_scalar(_FLUENT_CHART_YAML, "appVersion")

    def test_another_yq_fails_clearly(self, tmp_path, monkeypatch):
        """The jq-wrapper `yq` on PyPI shares the name but not the output: it
        re-serialises scalars, so it could misread a pin."""
        fake = tmp_path / "yq"
        fake.write_text("#!/usr/bin/env bash\necho 'yq 3.4.3'\n")
        fake.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
        with pytest.raises(RuntimeError, match="not mikefarah yq v4"):
            sync.yq_scalar(_FLUENT_CHART_YAML, "appVersion")


class TestSyncChartDerivedImages:
    """Operator images pinned to what their chart ships, not tracked on their own.

    Why: packages/infrastructure/AGENTS.md, "Chart-derived operator images".
    The line above each pin records the chart release it was read from, so
    `--check` can tell offline that a chart bump was never synced.
    """

    @staticmethod
    def _versions(env: str) -> dict[str, str]:
        return dict(
            line.split("=", 1)
            for line in env.splitlines()
            if line and not line.startswith("#")
        )

    def _sync(self, env: str, fetch, manifest: str = _MANIFEST):
        return sync.sync_chart_derived_images(
            env,
            self._versions(env),
            sync.parse_chart_manifest(manifest),
            _DERIVED,
            fetch,
        )

    def test_a_synced_chart_is_never_fetched(self):
        env = _ENV.replace(
            "FLUENT_OPERATOR_VERSION=4.4.0", "FLUENT_OPERATOR_VERSION=4.3.0"
        )

        def fetch(*_args):
            raise AssertionError("fetched a chart whose derived pins are current")

        assert self._sync(env, fetch) == (env, [])

    def test_a_bumped_chart_rewrites_its_images_and_their_provenance(self):
        calls = []

        def fetch(row, version, field):
            calls.append((row.name, version, field))
            text = _FLUENT_CHART_YAML if field == "appVersion" else _FLUENT_VALUES_YAML
            return sync.yq_scalar(text, field)

        new, changes = self._sync(_ENV, fetch)

        assert sorted(calls) == [
            ("fluent-operator", "4.4.0", "appVersion"),
            ("fluent-operator", "4.4.0", "fluentbit.image.tag"),
        ]
        assert (
            "# derived by sync-derived-versions.py from chart fluent-operator "
            "4.4.0 appVersion: 3.11.0\nFLUENT_OPERATOR_IMAGE_VERSION=3.11.0\n"
        ) in new
        assert (
            "# derived by sync-derived-versions.py from chart fluent-operator "
            "4.4.0 fluentbit.image.tag: 5.2.0\n"
            "FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION=5.2.0\n"
        ) in new
        assert "CNPG_OPERATOR_IMAGE_VERSION=1.30.1" in new
        assert len(changes) == 2

    def test_check_reports_a_stale_pin_without_the_network(self):
        new, changes = self._sync(_ENV, None)
        assert new == _ENV
        assert len(changes) == 2
        assert all("4.3.0" in c and "4.4.0" in c for c in changes)

    def test_check_reports_a_hand_edited_image_without_the_network(self):
        """An image bumped by hand, past the chart release that ships it, is
        drift even though its provenance line still names the current chart."""
        env = _ENV.replace(
            "CNPG_OPERATOR_IMAGE_VERSION=1.30.1", "CNPG_OPERATOR_IMAGE_VERSION=1.31.0"
        )
        new, changes = self._sync(env, None)
        assert new == env
        hand_edits = [c for c in changes if c.startswith("CNPG_OPERATOR_IMAGE_VERSION")]
        assert len(hand_edits) == 1
        assert "1.31.0" in hand_edits[0] and "1.30.1" in hand_edits[0]

    def test_a_hand_edited_image_is_restored_from_its_provenance(self):
        """The provenance line holds the chart's value, so the restore needs no
        network."""
        env = _ENV.replace(
            "FLUENT_OPERATOR_VERSION=4.4.0", "FLUENT_OPERATOR_VERSION=4.3.0"
        ).replace(
            "OTEL_OPERATOR_IMAGE_VERSION=0.161.0", "OTEL_OPERATOR_IMAGE_VERSION=0.162.0"
        )

        def fetch(*_args):
            raise AssertionError("fetched a chart whose provenance is current")

        new, changes = self._sync(env, fetch)
        assert new == env.replace(
            "OTEL_OPERATOR_IMAGE_VERSION=0.162.0", "OTEL_OPERATOR_IMAGE_VERSION=0.161.0"
        )
        assert len(changes) == 1

    def test_an_image_without_its_provenance_line_fails(self):
        env = _ENV.replace(
            "# derived by sync-derived-versions.py from chart cloudnative-pg "
            "0.29.1 appVersion: 1.30.1\n",
            "",
        )
        with pytest.raises(RuntimeError, match="CNPG_OPERATOR_IMAGE_VERSION"):
            self._sync(env, None)

    def test_a_field_the_chart_does_not_set_fails(self):
        with pytest.raises(
            RuntimeError, match=r"fluent-operator chart 4\.4\.0 sets no"
        ):
            self._sync(_ENV, lambda *_args: None)

    def test_an_empty_field_fails(self):
        with pytest.raises(RuntimeError, match="appVersion"):
            self._sync(_ENV, lambda *_args: "")

    def test_a_derived_image_whose_chart_has_no_manifest_row_fails(self):
        """A chart dropped from the manifest would leave its image pin with
        nothing to be read from; the sync refuses rather than skip it."""
        manifest = "".join(
            line
            for line in _MANIFEST.splitlines(keepends=True)
            if not line.startswith("cloudnative-pg|")
        )
        with pytest.raises(
            RuntimeError, match="operator-charts.manifest has no cloudnative-pg row"
        ):
            self._sync(_ENV, None, manifest)

    def test_a_manifest_version_that_is_not_one_env_pin_fails(self):
        """A literal chart version is not the pin Renovate bumps, so the image
        would never be re-read when the chart moves."""
        manifest = _MANIFEST.replace("|${CNPG_VERSION}", "|0.29.1")
        with pytest.raises(
            RuntimeError,
            match=r"cloudnative-pg's manifest version '0\.29\.1' is not one",
        ):
            self._sync(_ENV, None, manifest)

    def test_helm_show_rejects_a_chart_that_is_not_oci_or_https(self, monkeypatch):
        """A `url` row is a tarball download, not a chart `helm show` can
        address by name; reading it any other way could read another chart."""
        monkeypatch.setattr(sync.shutil, "which", lambda _name: "/usr/bin/helm")

        def run(*_args, **_kwargs):
            raise AssertionError("ran helm for a chart it cannot address")

        monkeypatch.setattr(sync.subprocess, "run", run)
        row = sync.ChartRow(
            "flink-kubernetes-operator",
            "url",
            "https://downloads.example/flink-kubernetes-operator-1.0.0-helm.tgz",
            "1.0.0",
        )
        with pytest.raises(RuntimeError, match="'url' row; only oci and https"):
            sync.helm_show(row, "1.0.0", "appVersion")


class TestHelmFetch:
    """The sync reads charts with `helm show`, from the source the install pulls."""

    @pytest.fixture
    def repo(self, tmp_path, monkeypatch):
        infra = tmp_path / "packages/infrastructure"
        infra.mkdir(parents=True)
        (infra / "operator-versions.env").write_text(_ENV)
        (infra / "operator-charts.manifest").write_text(_MANIFEST)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (tmp_path / "chart.yaml").write_text(_FLUENT_CHART_YAML)
        (tmp_path / "values.yaml").write_text(_FLUENT_VALUES_YAML)
        helm = bin_dir / "helm"
        helm.write_text(
            "#!/usr/bin/env bash\n"
            'echo "$*" >> "$FAKE_HELM_LOG"\n'
            '[[ -n "${FAKE_HELM_FAIL:-}" ]] && { echo boom >&2; exit 1; }\n'
            'cat "$FAKE_HELM_DIR/$2.yaml"\n'
        )
        helm.chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
        monkeypatch.setenv("FAKE_HELM_LOG", str(tmp_path / "helm.log"))
        monkeypatch.setenv("FAKE_HELM_DIR", str(tmp_path))
        return tmp_path

    @staticmethod
    def _run(repo: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(_SCRIPT), *args],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_write_mode_rewrites_the_env_file_from_the_chart(self, repo):
        result = self._run(repo)
        assert result.returncode == 0, result.stderr
        env = (repo / "packages/infrastructure/operator-versions.env").read_text()
        assert "FLUENT_OPERATOR_IMAGE_VERSION=3.11.0" in env
        assert "FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION=5.2.0" in env
        assert sorted((repo / "helm.log").read_text().splitlines()) == [
            "show chart fluent-operator --repo https://charts.example --version 4.4.0",
            "show values fluent-operator --repo https://charts.example --version 4.4.0",
        ]

    def test_an_oci_chart_is_shown_by_reference(self, repo):
        env = repo / "packages/infrastructure/operator-versions.env"
        env.write_text(
            env
            .read_text()
            .replace("FLUENT_OPERATOR_VERSION=4.4.0", "FLUENT_OPERATOR_VERSION=4.3.0")
            .replace("CNPG_VERSION=0.29.1", "CNPG_VERSION=0.30.0")
        )
        result = self._run(repo)
        assert result.returncode == 0, result.stderr
        assert (repo / "helm.log").read_text().splitlines() == [
            "show chart oci://ghcr.example/charts/cnpg --version 0.30.0"
        ]

    def test_check_mode_never_runs_helm(self, repo):
        result = self._run(repo, "--check")
        assert result.returncode == 1
        assert "FLUENT_OPERATOR_IMAGE_VERSION" in result.stdout
        assert not (repo / "helm.log").exists()

    def test_a_failed_fetch_fails_and_leaves_the_file_alone(self, repo, monkeypatch):
        monkeypatch.setenv("FAKE_HELM_FAIL", "1")
        result = self._run(repo)
        assert result.returncode != 0
        assert "boom" in result.stderr
        env = (repo / "packages/infrastructure/operator-versions.env").read_text()
        assert env == _ENV


class TestChartDerivedMapping:
    """Which operator-versions.env pins are derived, and from what."""

    def test_the_operator_images_read_from_their_charts(self):
        assert sync.CHART_DERIVED_IMAGES == {
            "OTEL_OPERATOR_IMAGE_VERSION": ("opentelemetry-operator", "appVersion"),
            "CNPG_OPERATOR_IMAGE_VERSION": ("cloudnative-pg", "appVersion"),
            "FLUENT_OPERATOR_IMAGE_VERSION": ("fluent-operator", "appVersion"),
            "FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION": (
                "fluent-operator",
                "fluentbit.image.tag",
            ),
            "ENVOY_PROXY_IMAGE_VERSION": ("gateway-helm", "DefaultEnvoyProxyImage"),
        }

    @pytest.mark.parametrize("var", sorted(sync.CHART_DERIVED_IMAGES))
    def test_a_derived_pin_carries_no_renovate_annotation(self, var):
        """An annotation would let Renovate move the image ahead of its chart."""
        lines = (_REPO_ROOT / sync.OPERATOR_VERSIONS_ENV).read_text().splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith(f"{var}="))
        assert lines[at - 1].startswith("# derived by sync-derived-versions.py "), (
            lines[at - 1]
        )
        assert "renovate:" not in lines[at - 2]


_SHARED_TYPES_GO = """package v1alpha1

const (
	// DefaultEnvoyProxyImage is the default image used by envoyproxy
	// renovate: datasource=docker
	DefaultEnvoyProxyImage = "docker.io/envoyproxy/envoy:distroless-v1.39.5@sha256:9d84"
	// DefaultRateLimitImage is the default image used by ratelimit.
	DefaultRateLimitImage = "docker.io/envoyproxy/ratelimit:master"
)
"""


class TestEnvoyProxyFromTheGatewayRelease:
    """The Envoy proxy image is the one the Envoy Gateway release defaults to.

    gateway-helm leaves `global.images.envoyProxy.image` empty, so the default
    is the gateway binary's `DefaultEnvoyProxyImage`, in its Go source at the
    release tag. install-operators.sh and helm-deploy-gateway.sh override it
    with ENVOY_PROXY_IMAGE_VERSION (the ECR mirror), so a pin Renovate moved on
    its own ran a proxy the controller was never released against
    (distroless-v1.38.0 under gateway v1.9.3, which ships v1.39.5).
    """

    @staticmethod
    def _row() -> sync.ChartRow:
        return sync.ChartRow(
            "gateway-helm",
            "oci",
            "oci://docker.io/envoyproxy/gateway-helm",
            "${ENVOY_GATEWAY_VERSION}",
        )

    def test_the_tag_is_read_from_the_release_source(self):
        urls = []

        def read(url: str) -> str:
            urls.append(url)
            return _SHARED_TYPES_GO

        assert sync.envoy_default_proxy_tag("v1.9.3", read) == "distroless-v1.39.5"
        assert urls == [
            "https://raw.githubusercontent.com/envoyproxy/gateway/v1.9.3/"
            "api/v1alpha1/shared_types.go"
        ]

    def test_a_tag_without_a_digest_is_read(self):
        source = _SHARED_TYPES_GO.replace("@sha256:9d84", "")
        assert sync.envoy_default_proxy_tag("v1.9.3", lambda _: source) == (
            "distroless-v1.39.5"
        )

    def test_a_source_without_the_default_fails(self):
        with pytest.raises(RuntimeError, match="DefaultEnvoyProxyImage"):
            sync.envoy_default_proxy_tag("v1.9.3", lambda _: "package v1alpha1\n")

    def test_the_derived_fetch_reads_the_source_not_the_chart(self, monkeypatch):
        monkeypatch.setattr(
            sync,
            "helm_show",
            lambda *_: pytest.fail("helm show has no DefaultEnvoyProxyImage"),
        )
        monkeypatch.setattr(
            sync, "envoy_default_proxy_tag", lambda version: f"from-{version}"
        )
        assert sync.fetch_derived(self._row(), "v1.9.3", "DefaultEnvoyProxyImage") == (
            "from-v1.9.3"
        )

    def test_other_fields_are_read_with_helm_show(self, monkeypatch):
        monkeypatch.setattr(sync, "helm_show", lambda row, v, f: f"{row.name} {v} {f}")
        assert sync.fetch_derived(self._row(), "v1.9.3", "appVersion") == (
            "gateway-helm v1.9.3 appVersion"
        )


class TestRebuiltImagesDefaultToTheirShipTags:
    """A chart default for an image Fangorn rebuilds is its ship tag, the only
    tag a registry has it under."""

    REPO_ROOT = Path(__file__).resolve().parents[4]
    INFRA = REPO_ROOT / "packages" / "infrastructure"

    def _rebuilt_vars(self) -> dict[str, str]:
        """Each `${VAR}` a manifest row of a rebuilt image is tagged with."""
        found = {}
        manifest = (self.INFRA / "operator-images.manifest").read_text()
        for line in manifest.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            name, _, tag, _ = line.split("|")
            dockerfile = self.INFRA / "docker" / "third-party" / name / "Dockerfile"
            match = re.fullmatch(r"\$\{(\w+)\}", tag)
            if dockerfile.is_file() and match:
                found[match.group(1)] = name
        return found

    def test_every_synced_rebuilt_image_is_mapped(self):
        synced = {
            env
            for mapping in (
                sync.OPERATOR_ENV_TO_VALUES_YAML,
                sync.FANGORN_ENV_TO_VALUES_YAML,
                sync.AUTH_ENV_TO_VALUES_YAML,
                sync.DATA_ENV_TO_VALUES_YAML,
                sync.GATEWAY_ENV_TO_VALUES_YAML,
            )
            for env in mapping
        }
        rebuilt = self._rebuilt_vars()
        expected = {env: rebuilt[env] for env in synced if env in rebuilt}
        assert sync.REBUILT_IMAGE_FOR_ENV == expected

    def test_the_ship_tag_replaces_the_upstream_one(self, monkeypatch):
        monkeypatch.chdir(self.REPO_ROOT)
        versions = sync.load_operator_versions(sync.OPERATOR_VERSIONS_ENV)
        shipped = sync.with_ship_tags(versions)
        assert shipped["KUBECTL_VERSION"] == sync.ship_tags(["kubectl"])["kubectl"]
        assert re.fullmatch(
            re.escape(versions["KUBECTL_VERSION"]) + r"-fangorn\.[0-9a-f]{12}",
            shipped["KUBECTL_VERSION"],
        )
        # Not rebuilt: unchanged.
        assert shipped["VALKEY_VERSION"] == versions["VALKEY_VERSION"]


class TestSyncRequirementPins:
    REQUIREMENTS = (
        "# comment kserve==0.0.1 stays\n"
        "kserve==0.20.0\n"
        "h3==4.5.0\n"
        "PyYAML==6.0.3\n"
        "\n"
        "cloudpickle==3.1.2  # trailing comment\n"
    )

    def test_rewrites_drifted_pins_and_keeps_layout(self):
        locked = {
            "kserve": ("0.20.0",),
            "h3": ("4.5.1",),
            "pyyaml": ("6.0.4",),
            "cloudpickle": ("3.1.3",),
        }
        new, changes = sync.sync_requirement_pins(self.REQUIREMENTS, locked)
        assert new == (
            "# comment kserve==0.0.1 stays\n"
            "kserve==0.20.0\n"
            "h3==4.5.1\n"
            "PyYAML==6.0.4\n"
            "\n"
            "cloudpickle==3.1.3  # trailing comment\n"
        )
        assert len(changes) == 3

    def test_noop_when_in_sync(self):
        locked = {
            "kserve": ("0.20.0",),
            "h3": ("4.5.0",),
            "pyyaml": ("6.0.3",),
            "cloudpickle": ("3.1.2",),
        }
        new, changes = sync.sync_requirement_pins(self.REQUIREMENTS, locked)
        assert new == self.REQUIREMENTS
        assert changes == []

    def test_unlocked_pin_is_left_alone(self):
        new, changes = sync.sync_requirement_pins("h3==4.5.0\n", {})
        assert new == "h3==4.5.0\n"
        assert changes == []

    def test_forked_lock_entry_raises(self):
        with pytest.raises(RuntimeError, match="several versions"):
            sync.sync_requirement_pins("h3==4.5.0\n", {"h3": ("4.5.0", "4.5.1")})

    def test_load_locked_versions_normalises_names(self, tmp_path):
        lock = tmp_path / "uv.lock"
        lock.write_text(
            'version = 1\n\n[[package]]\nname = "PyYAML"\nversion = "6.0.4"\n\n'
            '[[package]]\nname = "fangorn"\nsource = { virtual = "." }\n'
        )
        assert sync.load_locked_versions(lock) == {"pyyaml": ("6.0.4",)}


class TestRepoIsInSync:
    """The committed tree must already be derived.

    Renovate runs the sync as a postUpgradeTask, so a bump and its derived
    copies land in one commit; this catches a hand edit to either side that
    skipped the script, before a deploy reads the stale value.
    """

    REPO_ROOT = Path(__file__).resolve().parents[4]

    def test_check_passes(self):
        result = subprocess.run(
            [sys.executable, str(_SCRIPT), "--check"],
            cwd=self.REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, (
            "derived versions drifted; run "
            "`python3 packages/infrastructure/scripts/sync-derived-versions.py`:\n"
            + result.stdout
            + result.stderr
        )
