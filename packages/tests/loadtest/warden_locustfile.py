"""Warden load test — stress authorization hot paths.

Warden handles:
  1. ext_authz — called by Envoy on EVERY request (JWT verify + membership lookup)
  2. authorize — called by agents to resolve workspace + mint execution tokens
  3. Workspace/member/permission CRUD — management plane operations
  4. Permission checks — batch and single, called during tool access decisions

The ext_authz path is the critical bottleneck: every single request through
the gateway hits it. Under load, this means N concurrent users × M requests
each = N×M ext_authz calls, all doing JWT validation + PostgreSQL membership
lookups.

User classes:
  ExtAuthzFlood    — Models gateway traffic: high-frequency ext_authz calls
  AgentAuthorize   — Models agent sessions: authorize + permission checks
  WorkspaceAdmin   — Models admin operations: CRUD workspaces/members/permissions

Run:
    # Web UI
    uv run locust -f packages/tests/loadtest/warden_locustfile.py

    # Headless — stress ext_authz (the hot path)
    uv run locust -f packages/tests/loadtest/warden_locustfile.py \
        --headless -u 20 -r 5 -t 3m --host http://localhost:3000 \
        --tags ext-authz

    # Full mix — realistic traffic pattern
    uv run locust -f packages/tests/loadtest/warden_locustfile.py \
        --headless -u 10 -r 2 -t 3m --host http://localhost:3000

    # Admin CRUD stress (PostgreSQL pool pressure)
    uv run locust -f packages/tests/loadtest/warden_locustfile.py \
        --headless -u 5 -r 1 -t 2m --host http://localhost:3000 \
        --tags admin
"""

from __future__ import annotations

import logging
import os
import random
import string
import sys
import uuid

from gevent.pool import Group
from locust import HttpUser, between, events, tag, task

sys.path.insert(0, os.path.dirname(__file__))
from auth import get_auth_context

logger = logging.getLogger(__name__)

WARDEN_API = "/warden/api/v1"

_shared_state: dict = {}


@events.test_start.add_listener
def on_test_start(environment, **kwargs):
    """Authenticate and seed workspace state for load testing."""
    host = environment.host or os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")

    try:
        logger.info(f"Authenticating against {host}...")
        token, workspace_id, headers = get_auth_context(host)
        logger.info(f"Workspace: {workspace_id}")

        _shared_state["headers"] = headers
        _shared_state["token"] = token
        _shared_state["workspace_id"] = workspace_id
        _shared_state["host"] = host
        _shared_state["created_workspaces"] = []
        _shared_state["created_permissions"] = []
        _shared_state["ready"] = True
    except Exception:
        logger.exception("Setup failed — users will not run")
        _shared_state["ready"] = False


@events.test_stop.add_listener
def on_test_stop(environment, **kwargs):
    """Clean up created workspaces."""
    import requests

    host = _shared_state.get("host", "")
    headers = _shared_state.get("headers", {})

    for ws_id in _shared_state.get("created_workspaces", []):
        try:
            requests.delete(
                f"{host}{WARDEN_API}/workspaces/{ws_id}",
                headers=headers,
                timeout=5,
            )
        except Exception:
            pass


class ExtAuthzFlood(HttpUser):
    """Models gateway traffic hitting ext_authz on every request.

    This is the highest-throughput path in Warden. Every request through
    Envoy triggers ext_authz which does:
      1. Parse Authorization header
      2. Verify JWT (local ES256 for execution tokens, JWKS for identity tokens)
      3. Look up workspace memberships in PostgreSQL
      4. Return identity headers

    Under real load, a single page load can trigger 5-10 ext_authz calls
    (API calls from the UI). An agent session triggers dozens.
    """

    weight = 5
    wait_time = between(0.1, 0.5)

    def on_start(self):
        if not _shared_state.get("ready"):
            raise StopIteration("Setup failed")
        self.client.headers.update(_shared_state["headers"])

    @tag("ext-authz", "hot-path")
    @task(10)
    def ext_authz_check(self):
        """Single ext_authz call — the bread and butter."""
        self.client.get(
            f"{WARDEN_API}/ext-authz/xylem/api/v1/datasets",
            name="[ext-authz] check",
        )

    @tag("ext-authz", "hot-path")
    @task(5)
    def ext_authz_varied_paths(self):
        """ext_authz with varied upstream paths — tests path parsing."""
        paths = [
            "/entmoot/api/v1/executions",
            "/xylem/api/v1/datasets/search",
            "/xylem/api/v1/gateway/tools/search",
            "/roots/esri-query/mcp",
            "/entmoot/api/v1/chat",
        ]
        path = random.choice(paths)
        self.client.get(
            f"{WARDEN_API}/ext-authz{path}",
            name="[ext-authz] varied-path",
        )

    @tag("ext-authz", "hot-path")
    @task(3)
    def ext_authz_burst(self):
        """Burst of 5-8 concurrent ext_authz calls — models page load."""
        count = random.randint(5, 8)
        group = Group()
        for _ in range(count):
            group.spawn(self._single_ext_authz)
        group.join()

    def _single_ext_authz(self):
        self.client.get(
            f"{WARDEN_API}/ext-authz/xylem/api/v1/datasets",
            name="[ext-authz] burst",
        )

    @tag("ext-authz")
    @task(1)
    def ext_authz_no_token(self):
        """ext_authz without token — tests rejection path performance."""
        self.client.get(
            f"{WARDEN_API}/ext-authz/xylem/api/v1/datasets",
            headers={"Authorization": ""},
            name="[ext-authz] reject",
        )


class AgentAuthorize(HttpUser):
    """Models agent authorization flow.

    Every agent execution starts with an authorize call to resolve
    workspace context and mint an execution token. During execution,
    permission checks gate tool access.
    """

    weight = 3
    wait_time = between(1.0, 3.0)

    def on_start(self):
        if not _shared_state.get("ready"):
            raise StopIteration("Setup failed")
        self.client.headers.update(_shared_state["headers"])

    @tag("authorize", "agent")
    @task(5)
    def authorize_read(self):
        """Standard authorize call — agent starting an execution."""
        self.client.post(
            f"{WARDEN_API}/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            name="[authz] read",
        )

    @tag("authorize", "agent")
    @task(3)
    def authorize_tool_invoke(self):
        """Authorize a tool invocation — checks resource-level permissions."""
        tools = [
            "tool:esri/Query",
            "tool:ogc/GetFeature",
            "tool:analytics/RunSQL",
            "tool:location/SearchPlace",
        ]
        self.client.post(
            f"{WARDEN_API}/authorize",
            json={
                "subject": "agent",
                "action": "execute",
                "resource": random.choice(tools),
            },
            name="[authz] tool-invoke",
        )

    @tag("authorize", "agent")
    @task(2)
    def authorize_write(self):
        """Authorize a write operation."""
        self.client.post(
            f"{WARDEN_API}/authorize",
            json={
                "subject": "agent",
                "action": "write",
                "resource": f"dataset:{uuid.uuid4().hex[:12]}",
            },
            name="[authz] write",
        )

    @tag("authorize", "agent")
    @task(2)
    def permission_check(self):
        """Single permission check — called during tool access decisions."""
        ws_id = _shared_state["workspace_id"]
        self.client.post(
            f"{WARDEN_API}/workspaces/{ws_id}/permissions/check",
            json={
                "subject_id": "analyst",
                "action": "read",
                "resource_type": "dataset",
                "resource_id": "*",
            },
            name="[authz] permission-check",
        )

    @tag("authorize", "agent")
    @task(1)
    def permission_check_batch(self):
        """Batch permission check — agent checking access to multiple tools."""
        ws_id = _shared_state["workspace_id"]
        actions = ["read", "write", "execute", "manage"]
        checks = [
            {
                "subject_id": "analyst",
                "action": random.choice(actions),
                "resource_type": "tool",
                "resource_id": f"esri/{random.choice(['Query', 'Geocode', 'Route'])}",
            }
            for _ in range(random.randint(5, 15))
        ]
        self.client.post(
            f"{WARDEN_API}/workspaces/{ws_id}/permissions/check/batch",
            json={"checks": checks},
            name="[authz] batch-check",
        )


class WorkspaceAdmin(HttpUser):
    """Models admin/management operations under load.

    These hit PostgreSQL CRUD paths. Under normal operation they're
    low-frequency, but during onboarding or bulk provisioning they
    can spike. Tests that the DB pool handles mixed read/write load.
    """

    weight = 1
    wait_time = between(2.0, 5.0)

    def on_start(self):
        if not _shared_state.get("ready"):
            raise StopIteration("Setup failed")
        self.client.headers.update(_shared_state["headers"])

    @tag("admin", "workspace")
    @task(3)
    def list_workspaces(self):
        """List workspaces — paginated read."""
        self.client.get(
            f"{WARDEN_API}/workspaces",
            params={"limit": 20},
            name="[admin] list-workspaces",
        )

    @tag("admin", "workspace")
    @task(2)
    def get_workspace(self):
        """Get single workspace details."""
        ws_id = _shared_state["workspace_id"]
        self.client.get(
            f"{WARDEN_API}/workspaces/{ws_id}",
            name="[admin] get-workspace",
        )

    @tag("admin", "workspace")
    @task(1)
    def create_and_delete_workspace(self):
        """Create then delete a workspace — tests write path."""
        name = "loadtest-" + "".join(random.choices(string.ascii_lowercase, k=6))
        resp = self.client.post(
            f"{WARDEN_API}/workspaces",
            json={"name": name, "workspace_type": "team"},
            name="[admin] create-workspace",
        )
        if resp.status_code == 201:
            ws_id = resp.json().get("id")
            if ws_id:
                _shared_state["created_workspaces"].append(ws_id)
                # Immediately delete to avoid accumulation
                self.client.delete(
                    f"{WARDEN_API}/workspaces/{ws_id}",
                    name="[admin] delete-workspace",
                )
                _shared_state["created_workspaces"].remove(ws_id)

    @tag("admin", "members")
    @task(2)
    def list_members(self):
        """List workspace members."""
        ws_id = _shared_state["workspace_id"]
        self.client.get(
            f"{WARDEN_API}/workspaces/{ws_id}/members",
            name="[admin] list-members",
        )

    @tag("admin", "permissions")
    @task(2)
    def list_permissions(self):
        """List workspace permissions."""
        ws_id = _shared_state["workspace_id"]
        self.client.get(
            f"{WARDEN_API}/workspaces/{ws_id}/permissions",
            name="[admin] list-permissions",
        )

    @tag("admin", "health")
    @task(1)
    def health_check(self):
        """Warden health + readiness."""
        self.client.get("/warden/health", name="[admin] health")
        self.client.get("/warden/ready", name="[admin] ready")


class MemberBurst(HttpUser):
    """Models integration test fixture pattern — rapid workspace+member creation.

    This reproduces the burst that caused pool exhaustion in integ:
    many concurrent test fixtures each creating a workspace and adding
    2 members in quick succession. With multiple warden replicas and
    small pool sizes, this saturates the per-replica connection pool.

    Run:
        uv run locust -f packages/tests/loadtest/warden_locustfile.py \
            --headless -u 10 -r 10 -t 1m --host http://localhost:3000 \
            --tags member-burst
    """

    weight = 1
    wait_time = between(0.1, 0.5)

    def on_start(self):
        if not _shared_state.get("ready"):
            raise StopIteration("Setup failed")
        self.client.headers.update(_shared_state["headers"])

    @tag("member-burst", "admin")
    @task
    def create_workspace_add_members_delete(self):
        """Create workspace, add 2 members, authorize, delete — full fixture cycle."""
        suffix = uuid.uuid4().hex[:8]
        name = f"burst-{suffix}"

        # Create workspace
        resp = self.client.post(
            f"{WARDEN_API}/workspaces",
            json={"name": name, "workspace_type": "team"},
            name="[burst] create-workspace",
        )
        if resp.status_code != 201:
            return

        data = resp.json()
        ws_id = data.get("workspace", data).get("id", data.get("id"))
        if not ws_id:
            return

        try:
            # Add 2 members (the pattern that caused 500s)
            for role in ("member", "viewer"):
                user_id = f"burst-user-{role}-{suffix}"
                self.client.post(
                    f"{WARDEN_API}/workspaces/{ws_id}/members",
                    json={"user_id": user_id, "role": role},
                    name=f"[burst] add-{role}",
                )

            # Authorize in workspace (models the test assertion)
            self.client.post(
                f"{WARDEN_API}/authorize",
                json={"subject": "", "action": "read", "resource": "workspace"},
                headers={
                    **_shared_state["headers"],
                    "X-Fangorn-Workspace": ws_id,
                },
                name="[burst] authorize",
            )
        finally:
            self.client.delete(
                f"{WARDEN_API}/workspaces/{ws_id}",
                name="[burst] delete-workspace",
            )
