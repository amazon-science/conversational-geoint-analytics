"""The preflight render bridge — the same invariants, asserted before a deploy.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_preflight_render_bridge.py

`helm/render_invariants.py` is called from two places: this suite (CI, over the
environments checked in) and `scripts/_preflight.sh` (a live deploy, over the
environment being deployed). One definition, two callers — so a property that
gates a merge also gates a bring-up.

A gate is only worth waiting for if it fails on real defects, so every property
below is proved twice: once on a genuinely broken input, once on a good one. The
broken inputs are not invented — each is a defect class that has actually shipped:

  route with no backing Service   an environment inheriting another's gateway
                                  values file, so routes name Services its own
                                  overlay never creates
  image outside the registry      a private registry configured while the chart
                                  still resolves images somewhere else
  Secret nothing creates          a subsystem switched on naming a Secret no
                                  manifest, ExternalSecret or job will produce
  env name repeated               an overlay's ui.env repeating a name the
                                  production UI renders, which the next upgrade
                                  deletes from the running container
  unreachable edge                a malformed source range, or a non-LoadBalancer
                                  Service — both of which report healthy

Everything is `helm template` only: no cluster, no network, no `--validate`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import render_invariants
import yaml
from render_invariants import (
    DIRECT_ROOTS_ROUTES_ON,
    GATEWAY_CHART,
    PLATFORM_MANAGED_SECRETS,
    RenderError,
    SecretRef,
    check_environment,
    cluster_external_secret_targets,
    dangling_route_backends,
    envsubst,
    external_secret_targets,
    gateway_values_file,
    images_outside_registry,
    job_created_secret_names,
    render_gateway,
    render_platform,
    secret_references,
    unnamed_secret_references,
    unsatisfied_secret_references,
)

# A well-formed environment: its own gateway values file and its own overlay.
_GOOD = "review"

# The inheritance defect, expressed as an argument pair: `template`'s platform
# overlay with `review`'s gateway values file. This is exactly what the deleted
# values-review.yaml fallback did to every environment that had no file of its
# own — no mocking required to reproduce it.
_INHERITED_GATEWAY_ENV = "template"
_INHERITED_GATEWAY_SPEC = "review"


@pytest.fixture(autouse=True)
def _neutral_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Render from a known environment, not the developer's shell.

    The module substitutes `.tpl` placeholders from os.environ so preflight sees
    the values the deploy will. An ambient ECR_REGISTRY or TARGET would therefore
    change what these tests assert.
    """
    for name in (
        "ECR_REGISTRY",
        "TARGET",
        "FANGORN_CA_BUNDLE_SECRET",
        "FANGORN_DB_PROXY_ENABLED",
        "DB_IAM_AUTH",
    ):
        monkeypatch.delenv(name, raising=False)


class TestPassesOnAGoodEnvironment:
    def test_review_passes_every_property(self, capsys) -> None:
        assert check_environment(_GOOD) == 0
        out = capsys.readouterr().out
        for expected in (
            "charts render offline",
            "every HTTPRoute has a Service behind it",
            "every required Secret reference has a name",
            "every required Secret has a creator",
            "the Envoy service is a LoadBalancer",
        ):
            assert expected in out, out

    def test_scaffolded_environment_passes_out_of_the_box(self) -> None:
        """`make new-env` must produce something that passes its own gate.

        Otherwise the first thing a new operator meets is a red preflight.
        """
        assert check_environment("template") == 0

    def test_in_cluster_topology_also_passes(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """The non-proxy database topology reaches the same verdict.

        With FANGORN_DB_PROXY_ENABLED=false the per-service database Secrets are
        credited by the db-init Job rather than by the proxy ExternalSecrets — a
        path every other case (which defaults to proxy-enabled) leaves untested,
        yet one a legitimate in-cluster deploy takes.
        """
        monkeypatch.setenv("FANGORN_DB_PROXY_ENABLED", "false")
        assert check_environment(_GOOD) == 0
        assert "every required Secret has a creator" in capsys.readouterr().out

    @pytest.mark.parametrize("env", ["review", "integ"])
    def test_iam_auth_topology_passes_for_the_environments_that_run_it(
        self, env: str, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """review and integ deploy under IAM database auth (preflight exports
        DB_IAM_AUTH from the resolved deployment config before rendering).

        In that topology no credential ExternalSecret is applied, so every
        Secret the chart references must be one the deploy still creates —
        this is the render that caught the Iceberg catalog still mounting
        fangorn-db-credentials after its ExternalSecret was removed.
        """
        monkeypatch.setenv("DB_IAM_AUTH", "true")
        assert check_environment(env) == 0
        assert "every required Secret has a creator" in capsys.readouterr().out

    def test_iam_auth_render_mounts_no_db_credential_secret(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("DB_IAM_AUTH", "true")
        docs = render_platform(_GOOD)
        offenders = sorted(
            f"{ref.kind}/{ref.owner}: {ref.name}"
            for ref in secret_references(docs)
            if ref.name.endswith("db-credentials")
        )
        assert offenders == [], offenders

    def test_output_uses_the_preflight_framework_markers(self, capsys) -> None:
        check_environment(_GOOD)
        out = capsys.readouterr().out
        assert out.startswith("  ✓ ") or "\n  ✓ " in out


class TestCatchesRoutesWithNoBackingService:
    def test_inheriting_another_environments_gateway_values_fails(self, capsys) -> None:
        assert check_environment(_INHERITED_GATEWAY_ENV, _INHERITED_GATEWAY_SPEC) != 0
        err = capsys.readouterr().err
        assert "HTTPRoute(s) point at Services this deploy never creates" in err
        # Named, so the operator can act without reading a render.
        assert "fangorn-roots-geospatial-esri-1" in err
        assert "500" in err

    def test_the_same_pair_with_its_own_values_file_is_clean(self) -> None:
        gateway = render_gateway(_INHERITED_GATEWAY_ENV, DIRECT_ROOTS_ROUTES_ON)
        platform = render_platform(_INHERITED_GATEWAY_ENV)
        assert dangling_route_backends(gateway, platform) == []

    def test_inherited_routes_are_counted_not_sampled(self) -> None:
        dangling = dangling_route_backends(
            render_gateway(_INHERITED_GATEWAY_SPEC, DIRECT_ROOTS_ROUTES_ON),
            render_platform(_INHERITED_GATEWAY_ENV),
        )
        assert len(dangling) >= 5, dangling


class TestCatchesImagesOutsideThePrivateRegistry:
    def test_a_configured_registry_resolves_every_image(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """check_environment must render the image values the deploy re-sets.

        The chart leaves global.imageRegistry empty and the repos bare; the deploy
        supplies the registry prefix at `helm upgrade`. Rendering the blocking gate
        WITHOUT them made every image resolve "outside" the registry, so a real
        bootstrap of any scaffolded environment failed the gate. This is the case
        no test drove, so that shipped.
        """
        monkeypatch.setenv("ECR_REGISTRY", "mirror.invalid/fangorn-test")
        assert check_environment(_GOOD) == 0
        assert "every image resolves to mirror.invalid/fangorn-test" in (
            capsys.readouterr().out
        )

    def test_a_render_not_pointed_at_the_registry_still_escapes(self) -> None:
        """The property still catches an unredirected render.

        The air-gap defect is a registry configured while the chart is never
        pointed at it. A bare render (no image sets) must still show escapes, so
        the gate above cannot pass vacuously.
        """
        docs = render_platform(_GOOD)
        assert images_outside_registry(docs, "mirror.invalid/fangorn-test")

    def test_a_redirected_render_passes(self) -> None:
        mirror = "mirror.invalid/fangorn-test"
        docs = render_platform(
            _GOOD,
            {
                "global.imageRegistry": mirror,
                "global.pythonRepository": f"{mirror}/python",
                "global.pythonImageTag": "t",
                "global.predictorRepository": f"{mirror}/predictor",
                "global.predictorImageTag": "t",
                "global.uiRepository": f"{mirror}/ui",
                "global.uiImageTag": "t",
                "objectStorage.bucket": "b",
            },
        )
        assert images_outside_registry(docs, mirror) == []

    def test_unset_registry_warns_rather_than_passing_silently(self, capsys) -> None:
        assert check_environment(_GOOD) == 0
        assert "ECR_REGISTRY unset" in capsys.readouterr().err

    def test_the_images_roots_mlops_launches_are_checked_too(self) -> None:
        """No pod spec names the training and predictor images: roots-mlops-training
        reads them from `*_IMAGE` env vars and starts the pods at runtime."""
        mirror = "mirror.invalid/fangorn-test"
        docs = render_platform(_GOOD, {"global.imageRegistry": mirror})
        escaped = images_outside_registry(docs, mirror)
        assert any("predictor" in image for image in escaped), escaped


class TestCatchesSecretsNothingCreates:
    def test_a_referenced_secret_with_no_creator_fails(self, capsys) -> None:
        docs = render_platform(
            _GOOD, {"ui.envFromSecrets[0].secretName": "ghost-secret"}
        )
        created = cluster_external_secret_targets(_GOOD, proxy_enabled=True)
        unsatisfied = unsatisfied_secret_references(
            docs, created | set(PLATFORM_MANAGED_SECRETS)
        )
        assert "ghost-secret" in {ref.name for ref in unsatisfied}, [
            str(ref) for ref in unsatisfied
        ]

    def test_iceberg_without_secret_name_is_refused_at_render(self) -> None:
        """icebergStorage.enabled with an empty secretName is `required`-guarded, so
        the render is refused loud rather than emitting an unnamed secretKeyRef that
        would wedge every pod referencing it."""
        with pytest.raises(RenderError, match="icebergStorage.secretName"):
            render_platform(
                _GOOD,
                {"icebergStorage.enabled": "true", "icebergStorage.secretName": ""},
            )

    def test_unnamed_secret_reference_is_flagged(self) -> None:
        """The backstop for any subsystem NOT `required`-guarded: an empty
        `secretKeyRef.name` renders (the API server accepts it) and every pod
        referencing it sits in CreateContainerConfigError while the deploy reports
        success. The check must catch it wherever it appears in a manifest."""
        doc = {
            "kind": "Deployment",
            "metadata": {"name": "wedged"},
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {
                                "name": "c",
                                "env": [
                                    {
                                        "name": "DSN",
                                        "valueFrom": {
                                            "secretKeyRef": {"name": "", "key": "dsn"}
                                        },
                                    }
                                ],
                            }
                        ]
                    }
                }
            },
        }
        unnamed = unnamed_secret_references([doc])
        assert unnamed, "an empty required secretKeyRef name went unnoticed"
        assert all(ref.name == "" for ref in unnamed)

    def test_the_real_environment_has_no_unnamed_or_uncreated_secrets(self) -> None:
        docs = render_platform(_GOOD) + render_gateway(_GOOD)
        assert unnamed_secret_references(docs) == []
        assert check_environment(_GOOD) == 0

    def test_optional_references_are_not_flagged(self) -> None:
        """`optional: true` says the pod starts without it. Flagging it is noise.

        The openapi and per-server AWS credential refs are marked
        optional, and a check that reported them would be disabled within a week.
        """
        docs = [
            {
                "kind": "Deployment",
                "metadata": {"name": "roots-connectors-openapi"},
                "spec": {
                    "env": [
                        {
                            "valueFrom": {
                                "secretKeyRef": {
                                    "name": "openapi-api-key",
                                    "optional": True,
                                }
                            }
                        },
                        {"valueFrom": {"secretKeyRef": {"name": "required-one"}}},
                    ]
                },
            }
        ]
        unsatisfied = unsatisfied_secret_references(docs, set())
        assert [ref.name for ref in unsatisfied] == ["required-one"]


def _cluster_with_global_values(tmp_path: Path, global_values: dict) -> Path:
    """A copy of the `_GOOD` cluster directory with a global.yaml beside it."""
    clusters = tmp_path / "clusters"
    shutil.copytree(render_invariants.CLUSTERS_DIR / _GOOD, clusters / _GOOD)
    (clusters / _GOOD / "global.yaml").write_text(
        yaml.safe_dump({"global": global_values})
    )
    return clusters


class TestRendersEveryChartWithTheGlobalValues:
    """Every chart deploy passes clusters/<spec>/global.yaml, so preflight
    renders both charts with it."""

    _PULL = [{"name": "registry-pull"}]

    def test_the_platform_and_proxy_pods_get_its_pull_secrets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clusters = _cluster_with_global_values(
            tmp_path, {"imagePullSecrets": self._PULL}
        )
        monkeypatch.setattr(render_invariants, "CLUSTERS_DIR", clusters)
        (proxy,) = [d for d in render_gateway(_GOOD) if d["kind"] == "EnvoyProxy"]
        pod = proxy["spec"]["provider"]["kubernetes"]["envoyDeployment"]["pod"]
        assert pod["imagePullSecrets"] == self._PULL
        (xylem,) = [
            d
            for d in render_platform(_GOOD)
            if d["kind"] == "Deployment" and d["metadata"]["name"] == "fangorn-xylem"
        ]
        assert xylem["spec"]["template"]["spec"]["imagePullSecrets"] == self._PULL

    def test_a_pull_secret_created_out_of_band_passes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clusters = _cluster_with_global_values(
            tmp_path, {"imagePullSecrets": self._PULL}
        )
        monkeypatch.setattr(render_invariants, "CLUSTERS_DIR", clusters)
        assert check_environment(_GOOD) == 0


class TestCatchesRepeatedEnvNames:
    def test_a_container_listing_a_name_twice_fails(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        real = render_invariants.render_platform

        def with_a_repeat(env: str, sets: dict[str, str] | None = None) -> list[dict]:
            docs = real(env, sets)
            (xylem,) = [
                d
                for d in docs
                if d["kind"] == "Deployment"
                and d["metadata"]["name"] == "fangorn-xylem"
            ]
            env_list = xylem["spec"]["template"]["spec"]["containers"][0]["env"]
            env_list.append(dict(env_list[0]))
            return docs

        monkeypatch.setattr(render_invariants, "render_platform", with_a_repeat)
        assert check_environment(_GOOD) == 1
        assert "env name(s) repeated within a container" in capsys.readouterr().err

    def test_a_good_environment_says_so(self, capsys) -> None:
        assert check_environment(_GOOD) == 0
        assert "no container lists an env name twice" in capsys.readouterr().out


class TestExternalSecretTargetsAreReadCorrectly:
    def test_target_name_wins_over_metadata_name(self) -> None:
        """The proxy secrets' target deliberately differs from their own name.

        Keying on metadata.name would report every per-service database Secret as
        uncreated — and a check that fires on a healthy environment gets disabled.
        """
        docs = [
            {
                "kind": "ExternalSecret",
                "metadata": {"name": "warden-db-credentials-eso"},
                "spec": {"target": {"name": "warden-db-credentials"}},
            }
        ]
        assert external_secret_targets(docs) == {"warden-db-credentials"}

    def test_absent_target_falls_back_to_metadata_name(self) -> None:
        docs = [
            {
                "kind": "ExternalSecret",
                "metadata": {"name": "db-credentials"},
                "spec": {},
            }
        ]
        assert external_secret_targets(docs) == {"db-credentials"}

    def test_real_overlay_targets_are_found(self) -> None:
        targets = cluster_external_secret_targets(_GOOD, proxy_enabled=True)
        assert "fangorn-auth-secrets" in targets
        assert "warden-db-credentials" in targets

    def test_the_test_seed_secret_is_credited_only_where_shipped(self) -> None:
        """Applied whenever the overlay ships platform-test-seed-secrets.yaml,
        under either database auth mode; the template ships none."""
        for iam_auth in (False, True):
            review = cluster_external_secret_targets(
                _GOOD, proxy_enabled=True, iam_auth=iam_auth
            )
            assert "fangorn-test-seed-secret" in review
        template = cluster_external_secret_targets("template", proxy_enabled=True)
        assert "fangorn-auth-secrets" in template
        assert "fangorn-test-seed-secret" not in template

    def test_proxy_topology_gates_the_per_service_secrets(self) -> None:
        """Applied only in the RDS-Proxy topology, so the gate cannot be assumed.

        Without the proxy, db-init creates them instead — asserting them
        unconditionally would misreport one of the two supported topologies.
        """
        without_proxy = cluster_external_secret_targets(_GOOD, proxy_enabled=False)
        assert "warden-db-credentials" not in without_proxy
        assert "fangorn-auth-secrets" in without_proxy

    def test_iam_auth_gates_every_credential_secret(self) -> None:
        """Under IAM auth neither credential file is applied — the master
        credential (platform-password-secrets.yaml) nor the per-service ones —
        so crediting either would hide a chart consumer the deploy cannot feed.
        """
        password = cluster_external_secret_targets(_GOOD, proxy_enabled=True)
        assert "fangorn-db-credentials" in password
        iam = cluster_external_secret_targets(_GOOD, proxy_enabled=True, iam_auth=True)
        assert "fangorn-db-credentials" not in iam
        assert "warden-db-credentials" not in iam
        assert "fangorn-auth-secrets" in iam


class TestJobCreatedSecretsAreCredited:
    def test_names_the_db_init_script_creates_are_found(self) -> None:
        """db-init creates Secrets with kubectl inside its own shell body.

        No structural walk can see them, so the match is against the rendered
        script — derived from the render, not a hand-maintained list.
        """
        docs = render_platform(_GOOD)
        found = job_created_secret_names(
            docs, {"warden-db-credentials", "nope-not-here"}
        )
        assert "warden-db-credentials" in found
        assert "nope-not-here" not in found

    def test_a_render_with_no_creating_job_credits_nothing(self) -> None:
        assert job_created_secret_names([], {"anything"}) == set()

    def test_a_substring_of_a_created_name_is_not_credited(self) -> None:
        """The credit is a whole-name match, not a substring.

        `warden-db` is a substring of the real `warden-db-credentials` the db-init
        body creates; crediting it would let a genuinely-uncreated Secret of that
        name pass the "has a creator" property.
        """
        docs = render_platform(_GOOD)
        assert "warden-db" not in job_created_secret_names(docs, {"warden-db"})

    def test_a_create_in_one_job_does_not_vouch_for_another_jobs_reference(
        self,
    ) -> None:
        """A name is credited only by the Job whose OWN body creates it.

        A `kubectl create secret` in one Job must not credit a name that only
        appears — referenced, not created — in a different Job's body.
        """
        creator = {
            "kind": "Job",
            "metadata": {"name": "creator"},
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {"command": ["kubectl create secret generic made-here"]}
                        ]
                    }
                }
            },
        }
        referencer = {
            "kind": "Job",
            "metadata": {"name": "referencer"},
            "spec": {
                "template": {
                    "spec": {"containers": [{"command": ["echo only-referenced"]}]}
                }
            },
        }
        found = job_created_secret_names(
            [creator, referencer], {"made-here", "only-referenced"}
        )
        assert found == {"made-here"}


class TestCatchesAnUnreachableEdge:
    """The one reachability property the render itself decides: the edge Service
    must be a LoadBalancer. Source-range CIDRs are validated at the config
    boundary (deployment-config.ts) and covered by test_gateway_source_ranges.py.
    """

    def test_a_non_loadbalancer_service_fails(self, capsys) -> None:
        """ClusterIP in a cloud environment is not reachable from anywhere.

        Driven through check_environment — which renders internally — so the
        verdict path is exercised, not just the chart default. A temporary gateway
        values file carries review's routes but flips the edge Service to ClusterIP
        (the same source-tree-file technique the gateway-deploy suite uses), so the
        only property that fails is the reachability one.
        """
        spec = "clusteriponlytest"
        values_path = GATEWAY_CHART / f"values-{spec}.yaml"
        values_path.write_text(
            (GATEWAY_CHART / "values-review.yaml")
            .read_text()
            .replace("type: LoadBalancer", "type: ClusterIP")
        )
        try:
            assert check_environment(_GOOD, spec) != 0
            err = capsys.readouterr().err
            assert "not LoadBalancer" in err
            assert "Nothing outside the cluster can reach" in err
        finally:
            values_path.unlink(missing_ok=True)


class TestNoFallbackToAnotherEnvironment:
    def test_missing_values_file_fails_with_remediation(self, capsys) -> None:
        assert check_environment(_GOOD, "no-such-spec") != 0
        err = capsys.readouterr().err
        assert "gateway values file missing" in err
        assert "no fallback to another environment's file" in err
        assert "values-template.yaml" in err

    def test_resolution_never_returns_another_environments_file(self) -> None:
        with pytest.raises(FileNotFoundError):
            gateway_values_file("no-such-spec")

    def test_static_file_wins_over_a_template(self) -> None:
        assert gateway_values_file("review").name == "values-review.yaml"
        assert gateway_values_file("integ").name == "values-integ.yaml.tpl"


class TestRenderFailuresAreReportedNotSwallowed:
    def test_a_chart_that_cannot_render_fails_loudly(self, capsys) -> None:
        """A `required` the values do not satisfy must reach the operator.

        Swallowing helm's own message is the difference between a two-line fix
        and a bisect.
        """
        with pytest.raises(RenderError) as excinfo:
            render_gateway(
                _GOOD,
                {
                    "gateway.hostname": "fangorn.example.com",
                    "gateway.tlsTermination": "envoy",
                },
            )
        assert "tlsSecretName is required" in str(excinfo.value)

    def test_a_missing_overlay_is_named(self, capsys) -> None:
        # (env, spec) split: spec "review" resolves so the gateway renders, and the
        # failure is the platform overlay — the branch this test is named for.
        # check_environment("no-such-env") alone would fail at the gateway branch
        # first (env == spec), never reaching the overlay path.
        assert check_environment("no-such-env", "review") != 0
        err = capsys.readouterr().err
        assert "cluster overlay missing for 'no-such-env'" in err
        assert "no-such-env" in err  # the resolved path, not just the name

    def test_a_missing_helm_binary_says_so(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Not "chart does not render", which sends the reader to the chart.

        Without this check, helm absent from PATH surfaces as a missing values
        file, complete with remediation for a file that is right there.
        """
        monkeypatch.setenv("PATH", "/nonexistent")
        with pytest.raises(RenderError, match="`helm` is not on PATH"):
            render_platform(_GOOD)

    def test_a_missing_bash_binary_says_so(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The gateway render reads the deployment profile with bash.

        It shells out to scripts/_features-lib.sh deliberately — one parse, shared
        with the deploy — so bash is a dependency of this module and must be named
        when it is missing rather than surfacing as an unrenderable chart.
        """
        monkeypatch.setenv("PATH", "/nonexistent")
        with pytest.raises(RenderError, match="`bash` is not on PATH"):
            render_gateway(_GOOD)


class TestSecretReferenceShapes:
    """The walker must cover the shapes, not the templates.

    Each of these is a real way a manifest in this repo requires a Secret. A shape
    the walker misses is a whole family of references it silently approves.
    """

    @pytest.mark.parametrize(
        ("manifest", "expected_field"),
        [
            (
                {
                    "kind": "Deployment",
                    "metadata": {"name": "d"},
                    "spec": {"env": [{"valueFrom": {"secretKeyRef": {"name": "s"}}}]},
                },
                "secretKeyRef",
            ),
            (
                {
                    "kind": "Deployment",
                    "metadata": {"name": "d"},
                    "spec": {"envFrom": [{"secretRef": {"name": "s"}}]},
                },
                "envFrom.secretRef",
            ),
            (
                {
                    "kind": "Deployment",
                    "metadata": {"name": "d"},
                    "spec": {"volumes": [{"secret": {"secretName": "s"}}]},
                },
                "volume.secret",
            ),
            (
                {
                    "kind": "Deployment",
                    "metadata": {"name": "d"},
                    "spec": {"imagePullSecrets": [{"name": "s"}]},
                },
                "imagePullSecrets",
            ),
            (
                {
                    "kind": "SparkApplication",
                    "metadata": {"name": "s"},
                    "spec": {"driver": {"envSecretKeyRefs": {"K": {"name": "s"}}}},
                },
                "envSecretKeyRefs",
            ),
            (
                {
                    "kind": "Gateway",
                    "metadata": {"name": "g"},
                    "spec": {"certificateRefs": [{"kind": "Secret", "name": "s"}]},
                },
                "certificateRefs",
            ),
        ],
    )
    def test_every_shape_is_walked(self, manifest: dict, expected_field: str) -> None:
        refs = secret_references([manifest])
        assert [ref.field for ref in refs] == [expected_field]
        assert refs[0].name == "s"

    def test_a_pull_secret_needs_no_creator_in_the_render(self) -> None:
        """Registry credentials are created out of band, and a missing one does
        not stop the pod starting, so it must not fail the creator check."""
        manifest = {
            "kind": "Deployment",
            "metadata": {"name": "d"},
            "spec": {"imagePullSecrets": [{"name": "registry-credentials"}]},
        }
        assert unsatisfied_secret_references([manifest], created=set()) == []

    def test_a_projected_service_account_token_is_not_a_secret_reference(self) -> None:
        """The kubelet mints it. Flagging it would fire on every worker pod."""
        manifest = {
            "kind": "Deployment",
            "metadata": {"name": "d"},
            "spec": {
                "volumes": [
                    {
                        "name": "warden-sa-token",
                        "projected": {
                            "sources": [{"serviceAccountToken": {"audience": "warden"}}]
                        },
                    }
                ]
            },
        }
        assert secret_references([manifest]) == []

    def test_the_real_render_exercises_more_than_one_shape(self) -> None:
        docs = render_platform(_GOOD, {"global.caBundle.secretName": "region-ca"})
        fields = {ref.field for ref in secret_references(docs)}
        assert {"secretKeyRef", "volume.secret"} <= fields, fields


def test_envsubst_leaves_no_unexpanded_placeholders() -> None:
    """An unset ${VAR} must become empty, not survive into a manifest.

    A literal "${EIP_ALLOCATIONS}" reaching an annotation is consumed as a real
    value, and the offline render would assert against a string no deploy produces.
    """
    rendered = envsubst("a: ${SET_ME}\nb: ${UNSET_ONE}\n", {"SET_ME": "x"})
    assert yaml.safe_load(rendered) == {"a": "x", "b": None}
    assert "${" not in rendered


def test_secret_ref_renders_readably() -> None:
    ref = SecretRef(
        name="",
        kind="Deployment",
        owner="fangorn-xylem",
        field="secretKeyRef",
        optional=False,
    )
    assert str(ref) == "<empty> (Deployment/fangorn-xylem secretKeyRef)"
