"""Every server the chart starts outlives the gateway's idle upstream connections.

Envoy pools upstream connections and closes an idle one after the route's
``connectionIdleTimeout``. A server that closes it first (uvicorn's own default
is 5 seconds) lets Envoy send the next request down a socket the server has
just reaped, and the client sees an intermittent ``503 UC``. In-cluster httpx
clients race the same way: their pool expiry is also 5 seconds.

A ``uvicorn`` started from the command line does not read the services'
``timeout_keep_alive`` settings, so the chart appends
``--timeout-keep-alive`` from ``global.serverKeepAliveSeconds`` to every
uvicorn container, and sets the standalone UI's Next.js ``KEEP_ALIVE_TIMEOUT``
(Node's own default is also 5 seconds) from the same value. These renders prove each one
carries it, above the largest idle timeout the gateway chart sets, and that
every platform route the gateway serves sets one.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest
from helm_test_helpers import (
    AWS_ENV_VALUES_FILES,
    HELM_ROOT,
    find_manifest,
    helm_template_chart,
    render_aws_env,
    render_local_env,
)

PLATFORM_ROUTES = ("fangorn-entmoot", "fangorn-warden", "fangorn-xylem")
GATEWAY_ROUTES = (*PLATFORM_ROUTES, "fangorn-ui")


def _seconds(duration: str) -> int:
    match = re.fullmatch(r"(\d+)s", duration)
    assert match, f"unexpected duration {duration!r}"
    return int(match.group(1))


def _gateway_idle_timeouts() -> dict[str, int]:
    """Route name -> its ``connectionIdleTimeout`` in seconds."""
    timeouts = {}
    for policy in helm_template_chart(HELM_ROOT / "gateway"):
        if policy.get("kind") != "BackendTrafficPolicy":
            continue
        idle = ((policy["spec"].get("timeout") or {}).get("http") or {}).get(
            "connectionIdleTimeout"
        )
        for target in policy["spec"]["targetRefs"]:
            if idle is not None:
                timeouts[target["name"]] = _seconds(idle)
    return timeouts


def _uvicorn_keep_alive(manifests: list[dict]) -> dict[str, int | None]:
    """Deployment name -> the ``--timeout-keep-alive`` its uvicorn passes."""
    found = {}
    for manifest in manifests:
        if manifest.get("kind") != "Deployment":
            continue
        for container in manifest["spec"]["template"]["spec"]["containers"]:
            if not any(
                Path(str(part)).name == "uvicorn"
                for part in container.get("command") or []
            ):
                continue
            args = [str(arg) for arg in container.get("args") or []]
            flag = "--timeout-keep-alive"
            value = int(args[args.index(flag) + 1]) if flag in args else None
            assert args.count(flag) <= 1, f"{manifest['metadata']['name']}: {args}"
            found[manifest["metadata"]["name"]] = value
    return found


@pytest.fixture(scope="module")
def longest_idle_timeout() -> int:
    return max(_gateway_idle_timeouts().values())


class TestGatewayIdleTimeouts:
    @pytest.mark.parametrize("route", GATEWAY_ROUTES)
    def test_every_platform_route_sets_one(self, route: str) -> None:
        assert route in _gateway_idle_timeouts()


def _render(env_name: str) -> list[dict]:
    return render_local_env() if env_name == "local" else render_aws_env(env_name)


def _ui_keep_alive_ms(manifests: list[dict]) -> str | None:
    """The ``KEEP_ALIVE_TIMEOUT`` the UI's Next.js server is started with."""
    ui = find_manifest(manifests, "Deployment", "fangorn-ui")
    for container in ui["spec"]["template"]["spec"]["containers"]:
        for entry in container.get("env") or []:
            if entry["name"] == "KEEP_ALIVE_TIMEOUT":
                return entry["value"]
    return None


class TestUvicornKeepAlive:
    @pytest.mark.parametrize("env_name", ["local", *sorted(AWS_ENV_VALUES_FILES)])
    def test_every_uvicorn_outlives_the_gateway(
        self, env_name: str, longest_idle_timeout: int
    ) -> None:
        keep_alive = _uvicorn_keep_alive(_render(env_name))

        assert set(PLATFORM_ROUTES) <= set(keep_alive)
        assert {
            name: value
            for name, value in keep_alive.items()
            if value is None or value <= longest_idle_timeout
        } == {}

    @pytest.mark.parametrize(
        "keep_alive_args",
        [["--timeout-keep-alive", "5"], ["--timeout-keep-alive=5"]],
    )
    def test_an_args_list_that_sets_it_fails_the_render(
        self, keep_alive_args: list[str]
    ) -> None:
        args = ["fangorn.xylem.api.rest.main:create_app", "--factory", *keep_alive_args]

        with pytest.raises(subprocess.CalledProcessError) as failed:
            render_local_env({"xylem": {"args": args}})

        assert "xylem: args must not set --timeout-keep-alive" in failed.value.stderr

    @pytest.mark.parametrize(
        "command",
        [["/app/.venv/bin/uvicorn"], ["python", "-m", "uvicorn"]],
    )
    def test_uvicorn_launched_another_way_still_gets_it(
        self, command: list[str], longest_idle_timeout: int
    ) -> None:
        manifests = render_local_env({"xylem": {"command": command}})

        assert _uvicorn_keep_alive(manifests)["fangorn-xylem"] > longest_idle_timeout


class TestUiKeepAlive:
    @pytest.mark.parametrize("env_name", sorted(AWS_ENV_VALUES_FILES))
    def test_the_ui_outlives_the_gateway(
        self, env_name: str, longest_idle_timeout: int
    ) -> None:
        keep_alive_ms = _ui_keep_alive_ms(render_aws_env(env_name))

        assert keep_alive_ms is not None
        assert int(keep_alive_ms) > longest_idle_timeout * 1000

    def test_a_ui_env_that_sets_it_fails_the_render(self) -> None:
        values = {
            "ui": {
                "hotReload": {"enabled": False},
                "env": {"KEEP_ALIVE_TIMEOUT": "5000"},
            }
        }

        with pytest.raises(subprocess.CalledProcessError) as failed:
            render_local_env(values)

        assert "ui: env must not set KEEP_ALIVE_TIMEOUT" in failed.value.stderr
