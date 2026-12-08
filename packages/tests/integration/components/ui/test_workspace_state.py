"""Integration tests for the workspace UI state persistence API.

Tests the /api/workspace-state/{workspaceId} BFF endpoint which persists
viewport layout trees per user/workspace.

Requires:
- Running UI service (Next.js) on the gateway
- PostgreSQL with ui.workspace_ui_state table
- Better Auth session (obtained via sign-in flow)

Run with:
    uv run pytest packages/tests/integration/components/ui/ -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

WORKSPACE_STATE_PATH = "/api/workspace-state"

SAMPLE_LAYOUT = {
    "type": "split",
    "id": "root",
    "direction": "horizontal",
    "ratio": 0.6,
    "children": [
        {
            "type": "viewport",
            "id": "chat-1",
            "viewport": "chat",
            "state": {"chatId": "test-chat-123"},
        },
        {
            "type": "viewport",
            "id": "map-1",
            "viewport": "map",
            "state": {"mapView": {"longitude": -77.0, "latitude": 38.9, "zoom": 12}},
        },
    ],
}

SAMPLE_ANNOTATIONS = [
    {
        "id": "ann-1",
        "type": "marker",
        "coordinates": [-77.0, 38.9],
        "color": "#ef4444",
        "opacity": 1,
        "createdAt": "2026-01-01T00:00:00Z",
        "source": "user",
    },
]

UPDATED_LAYOUT = {
    "type": "split",
    "id": "root",
    "direction": "vertical",
    "ratio": 0.5,
    "children": [
        {
            "type": "viewport",
            "id": "plan-1",
            "viewport": "plan",
            "state": {"viewMode": "detail", "planId": "plan-xyz"},
        },
        {
            "type": "viewport",
            "id": "alerts-1",
            "viewport": "alerts",
            "state": {"viewMode": "list"},
        },
    ],
}


async def _get_session_cookie(
    http_client: httpx.AsyncClient,
    gateway_url: str,
) -> dict[str, str]:
    """Obtain a Better Auth session cookie via the sign-in API.

    Uses the test admin credentials configured in Better Auth's
    email+password plugin (available in dev/test environments).
    """
    sign_in_url = f"{gateway_url}/api/auth/sign-in/email"
    response = await http_client.post(
        sign_in_url,
        json={
            "email": "admin@fangorn.local",
            "password": "admin123",
        },
        follow_redirects=False,
        timeout=10.0,
    )

    if response.status_code not in (200, 302):
        # The ONLY sanctioned skip is when email+password auth is deliberately
        # disabled in this deployment (production uses OIDC/Keycloak; the
        # email+password plugin is a dev-only convenience). Better Auth signals
        # that with code EMAIL_PASSWORD_DISABLED. Any OTHER failure (500, a
        # genuine credential rejection when the plugin IS enabled, etc.) is a
        # real auth regression and must FAIL — not skip green.
        body_code = ""
        try:
            body_code = (response.json() or {}).get("code", "")
        except (ValueError, AttributeError):
            pass
        if body_code == "EMAIL_PASSWORD_DISABLED":
            pytest.skip(
                "Better Auth email+password is disabled in this deployment "
                "(dev-only plugin); workspace-state cookie tests need it."
            )
        if response.status_code == 429:
            # Transient rate-limit from Better Auth — not an auth regression.
            pytest.skip("Better Auth rate-limited the sign-in (429); transient.")
        pytest.fail(
            f"Better Auth sign-in failed unexpectedly (status "
            f"{response.status_code}, code={body_code!r}): {response.text[:200]}. "
            "Email+password is enabled but authentication did not succeed — a "
            "real auth regression, not a reason to skip."
        )

    cookies = {}
    for cookie_header in response.headers.get_list("set-cookie"):
        parts = cookie_header.split(";")[0]
        if "=" in parts:
            name, value = parts.split("=", 1)
            cookies[name.strip()] = value.strip()

    if not cookies:
        body = response.json() if response.status_code == 200 else {}
        token = body.get("token") or body.get("session", {}).get("token")
        if token:
            cookies["better-auth.session_token"] = token

    # Sign-in succeeded (200/302) but produced no session cookie/token — that is
    # a broken auth response, not a skippable condition.
    assert cookies, (
        f"Better Auth sign-in returned {response.status_code} but no session "
        f"cookie or token: {response.text[:200]}"
    )

    return cookies


@pytest.fixture
async def session_cookies(
    http_client: httpx.AsyncClient,
    gateway_url: str,
) -> dict[str, str]:
    """Better Auth session cookies for workspace state API."""
    return await _get_session_cookie(http_client, gateway_url)


@pytest.fixture
def state_url(gateway_url: str, workspace_id: str) -> str:
    """Full URL for workspace state API."""
    return f"{gateway_url}{WORKSPACE_STATE_PATH}/{workspace_id}"


class TestWorkspaceStateGet:
    """GET /api/workspace-state/{workspaceId}"""

    async def test_returns_null_when_no_state_saved(
        self,
        http_client: httpx.AsyncClient,
        state_url: str,
        session_cookies: dict[str, str],
    ) -> None:
        """Returns null body when no layout has been persisted yet."""
        response = await http_client.get(
            state_url,
            cookies=session_cookies,
            timeout=10.0,
        )
        assert response.status_code == 200
        body = response.json()
        assert body is None or body == {}

    async def test_returns_401_without_session(
        self,
        http_client: httpx.AsyncClient,
        state_url: str,
    ) -> None:
        """Returns 307 redirect when no session cookie is provided (deny-by-default proxy)."""
        response = await http_client.get(
            state_url, timeout=10.0, follow_redirects=False
        )
        assert response.status_code == 307


class TestWorkspaceStatePut:
    """PUT /api/workspace-state/{workspaceId}"""

    async def test_saves_layout_and_annotations(
        self,
        http_client: httpx.AsyncClient,
        state_url: str,
        session_cookies: dict[str, str],
    ) -> None:
        """PUT persists layout_tree and annotations, GET retrieves them."""
        put_response = await http_client.put(
            state_url,
            json={
                "layout_tree": SAMPLE_LAYOUT,
                "annotations": SAMPLE_ANNOTATIONS,
                "preset_name": None,
            },
            cookies=session_cookies,
            timeout=10.0,
        )
        assert put_response.status_code == 204

        get_response = await http_client.get(
            state_url,
            cookies=session_cookies,
            timeout=10.0,
        )
        assert get_response.status_code == 200

        state = get_response.json()
        assert state is not None
        assert state["layout_tree"] == SAMPLE_LAYOUT
        assert state["annotations"] == SAMPLE_ANNOTATIONS

    async def test_preserves_viewport_node_state(
        self,
        http_client: httpx.AsyncClient,
        state_url: str,
        session_cookies: dict[str, str],
    ) -> None:
        """Per-viewport state fields (chatId, mapView, planId) round-trip correctly."""
        await http_client.put(
            state_url,
            json={
                "layout_tree": SAMPLE_LAYOUT,
                "annotations": [],
                "preset_name": None,
            },
            cookies=session_cookies,
            timeout=10.0,
        )

        response = await http_client.get(
            state_url,
            cookies=session_cookies,
            timeout=10.0,
        )
        state = response.json()
        layout = state["layout_tree"]

        assert layout["children"][0]["state"] == {"chatId": "test-chat-123"}
        assert layout["children"][1]["state"] == {
            "mapView": {"longitude": -77.0, "latitude": 38.9, "zoom": 12}
        }

    async def test_overwrites_previous_state(
        self,
        http_client: httpx.AsyncClient,
        state_url: str,
        session_cookies: dict[str, str],
    ) -> None:
        """Second PUT overwrites the first layout entirely."""
        await http_client.put(
            state_url,
            json={
                "layout_tree": SAMPLE_LAYOUT,
                "annotations": SAMPLE_ANNOTATIONS,
                "preset_name": "analysis",
            },
            cookies=session_cookies,
            timeout=10.0,
        )

        await http_client.put(
            state_url,
            json={
                "layout_tree": UPDATED_LAYOUT,
                "annotations": [],
                "preset_name": None,
            },
            cookies=session_cookies,
            timeout=10.0,
        )

        response = await http_client.get(
            state_url,
            cookies=session_cookies,
            timeout=10.0,
        )
        state = response.json()
        assert state["layout_tree"] == UPDATED_LAYOUT
        assert state["annotations"] == []
        assert state["preset_name"] is None

    async def test_returns_401_without_session(
        self,
        http_client: httpx.AsyncClient,
        state_url: str,
    ) -> None:
        """Returns 307 redirect when no session cookie is provided (deny-by-default proxy)."""
        response = await http_client.put(
            state_url,
            json={
                "layout_tree": SAMPLE_LAYOUT,
                "annotations": [],
                "preset_name": None,
            },
            timeout=10.0,
            follow_redirects=False,
        )
        assert response.status_code == 307

    async def test_deeply_nested_layout_persists(
        self,
        http_client: httpx.AsyncClient,
        state_url: str,
        session_cookies: dict[str, str],
    ) -> None:
        """Complex nested split layout with many viewports round-trips."""
        deep_layout = {
            "type": "split",
            "id": "root",
            "direction": "horizontal",
            "ratio": 0.7,
            "children": [
                {
                    "type": "split",
                    "id": "left",
                    "direction": "vertical",
                    "ratio": 0.5,
                    "children": [
                        {
                            "type": "viewport",
                            "id": "v1",
                            "viewport": "chat",
                            "state": {"chatId": "c-1"},
                        },
                        {
                            "type": "viewport",
                            "id": "v2",
                            "viewport": "plan",
                            "state": {
                                "viewMode": "detail",
                                "planId": "p-1",
                                "nodeId": "n-1",
                            },
                        },
                    ],
                },
                {
                    "type": "split",
                    "id": "right",
                    "direction": "vertical",
                    "ratio": 0.6,
                    "children": [
                        {
                            "type": "viewport",
                            "id": "v3",
                            "viewport": "map",
                            "state": {
                                "mapView": {"longitude": 0, "latitude": 0, "zoom": 2}
                            },
                        },
                        {
                            "type": "viewport",
                            "id": "v4",
                            "viewport": "alerts",
                            "state": {"viewMode": "detail", "alertId": "a-1"},
                        },
                    ],
                },
            ],
        }

        await http_client.put(
            state_url,
            json={"layout_tree": deep_layout, "annotations": [], "preset_name": None},
            cookies=session_cookies,
            timeout=10.0,
        )

        response = await http_client.get(
            state_url,
            cookies=session_cookies,
            timeout=10.0,
        )
        assert response.json()["layout_tree"] == deep_layout
