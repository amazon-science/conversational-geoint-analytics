"""A person's chats, turns and runs are theirs, against the deployed stack.

A chat belongs to the person who started it, in the workspace it was started in,
and so do its turns and their runs. A colleague in that workspace, member or
viewer, who knows a chat's or a run's id gets the 404 a missing one gets: they
cannot read, rename, archive or delete the chat, send a turn into it, regenerate
one of its requests, or read, cancel or steer one of its runs. A user of another
workspace gets the same. A new chat id becomes its first claimant's. Script runs
are the exception: they are the script's run history, which every role in the
workspace reads, while running a script still needs its ``execute`` grant and
cancelling a run stays its starter's.

Every refusal is checked twice: the attacker's answer, and the owner's state
after it (the chat's fields and requests, the run's status, what was queued).
A refused turn is given ``SETTLE_S`` to surface before "nothing was queued" is
believed, so a refusal answered after the job was enqueued still fails.

None of this waits for a model's answer, so nothing here is marked ``llm``. A
submitted turn only has to exist; the tests that read a turn's persisted request
wait for the worker to start the turn, which it records before any model call.
Every accepted execution is cancelled on teardown.

Run with:
    make dev && make port-forward
    uv run pytest \\
        packages/tests/integration/components/entmoot/test_chat_and_run_ownership.py -v
"""

import asyncio
import base64
import contextlib
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from functools import partial

import httpx
import pytest
from fixtures.auth import ensure_personal_workspace
from pydantic import BaseModel

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.usefixtures("require_entmoot", "require_warden", "require_keycloak"),
]

TURN_PROMPT = "Reply with the single word: ok"
SETTLE_S = 5.0
PERSIST_DEADLINE_S = 90.0
POLL_INTERVAL_S = 1.0
MAX_PAGES = 50
STOPPED = frozenset({"cancelling", "cancelled"})
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
CHAT_NOT_FOUND = "Chat not found"
EXECUTION_NOT_FOUND = "Execution not found"

Cleanup = list[Callable[[], Awaitable[httpx.Response]]]


class SharedWorkspace(BaseModel):
    """A workspace the default test user owns, with a member and a viewer in it."""

    id: str
    owner_id: str
    member_id: str
    viewer_id: str


@pytest.fixture
async def shared_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    unique_id: str,
    role_member_user_id: str,
    role_viewer_user_id: str,
) -> AsyncGenerator[SharedWorkspace, None]:
    """A fresh workspace the default test user owns, archived on teardown.

    The role-member test user (``test-role-editor``) is a member of it and
    ``test-role-viewer`` a viewer: the owner's colleagues, with every right their
    role gives.
    """
    created = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces",
        json={"name": f"ChatOwnership {unique_id}"},
    )
    assert created.status_code == 201, f"Fixture setup failed: {created.text}"
    workspace = created.json()["workspace"]
    try:
        for user_id, role in (
            (role_member_user_id, "member"),
            (role_viewer_user_id, "viewer"),
        ):
            added = await authenticated_client.post(
                f"{warden_url}/api/v1/workspaces/{workspace['id']}/members",
                json={"user_id": user_id, "role": role},
            )
            assert added.status_code == 201, f"Adding the {role} failed: {added.text}"
        yield SharedWorkspace(
            id=workspace["id"],
            owner_id=workspace["owner_id"],
            member_id=role_member_user_id,
            viewer_id=role_viewer_user_id,
        )
    finally:
        await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{workspace['id']}"
        )


@pytest.fixture
async def cleanup(shared_workspace: SharedWorkspace) -> AsyncGenerator[Cleanup, None]:
    """Calls that undo what a test made, run newest first.

    Depending on ``shared_workspace`` runs them before the workspace is archived.
    Each is best-effort, so a teardown failure cannot mask the test's own.
    """
    steps: Cleanup = []
    yield steps
    for step in reversed(steps):
        with contextlib.suppress(httpx.HTTPError):
            await step()


@pytest.fixture
def colleagues(
    role_member_client: httpx.AsyncClient,
    role_viewer_client: httpx.AsyncClient,
) -> dict[str, httpx.AsyncClient]:
    """The owner's colleagues in the shared workspace, by role."""
    return {"member": role_member_client, "viewer": role_viewer_client}


@pytest.fixture
async def member_home_id(http_client: httpx.AsyncClient, role_member_token: str) -> str:
    """The member's personal workspace: somewhere else the member may act."""
    workspace = await ensure_personal_workspace(
        http_client, role_member_token, error_subject="Member's personal workspace"
    )
    return workspace["id"]


@pytest.fixture
async def owner_script(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    shared_workspace: SharedWorkspace,
    cleanup: Cleanup,
) -> str:
    """A script the owner saved in the shared workspace; deleted on teardown."""
    script_id = f"script-{uuid.uuid4().hex}"
    saved = await authenticated_client.post(
        f"{entmoot_url}/scripts",
        json={"id": script_id, "name": "ownership-check", "code": "x = 1\nx"},
        headers=_in(shared_workspace.id),
    )
    assert saved.status_code == 201, f"Fixture setup failed: {saved.text}"
    cleanup.append(
        partial(
            authenticated_client.delete,
            f"{entmoot_url}/scripts/{script_id}",
            headers=_in(shared_workspace.id),
        )
    )
    return script_id


def _in(workspace_id: str) -> dict[str, str]:
    """Headers that make a request act in ``workspace_id``."""
    return {"X-Fangorn-Workspace": workspace_id}


def _fresh_chat_id(tag: str) -> str:
    """A chat id nobody holds yet, within the 21 characters of a chat id."""
    return f"{tag}-{uuid.uuid4().hex[:16]}"


def _turn(
    content: str = TURN_PROMPT,
    *,
    session_id: str | None = None,
    regenerate_request_id: str | None = None,
) -> dict:
    """A builtin chat turn's submission body."""
    return {
        "params": {
            "type": "agent",
            "agent_id": "chat",
            "messages": [{"role": "user", "content": content}],
            "session_id": session_id,
            "regenerate_request_id": regenerate_request_id,
        }
    }


def _script_run(script_id: str) -> dict:
    """A script run's submission body."""
    return {"params": {"type": "script", "script_id": script_id}}


def _image() -> dict:
    """A map snapshot reply the route accepts: it checks JPEG magic bytes only."""
    return {
        "image_base64": base64.b64encode(JPEG).decode(),
        "media_type": "image/jpeg",
        "width": 800,
        "height": 500,
    }


def _assert_not_found(response: httpx.Response, detail: str, who: str) -> None:
    """The route's own 404, not a mistyped path's generic one."""
    assert response.status_code == 404, f"{who}: {response.status_code} {response.text}"
    assert response.json()["detail"] == detail, f"{who}: {response.text}"


def _cancel_later(
    cleanup: Cleanup,
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    execution_id: str,
) -> None:
    """Cancel ``execution_id`` as its starter on teardown."""
    cleanup.append(
        partial(
            client.post,
            f"{entmoot_url}/executions/{execution_id}/cancel",
            headers=_in(workspace_id),
        )
    )


def _forget_chat(
    cleanup: Cleanup,
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    chat_id: str,
) -> None:
    """Delete ``chat_id`` as its holder on teardown."""
    cleanup.append(
        partial(
            client.delete, f"{entmoot_url}/chat/{chat_id}", headers=_in(workspace_id)
        )
    )


async def _submit(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, body: dict
) -> httpx.Response:
    """POST an execution submission in ``workspace_id``."""
    return await client.post(
        f"{entmoot_url}/executions", json=body, headers=_in(workspace_id)
    )


async def _submit_refused(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    body: dict,
    cleanup: Cleanup,
) -> httpx.Response:
    """Submit a turn the test expects refused; one accepted anyway is undone.

    A refusal that regresses to 202 queues a real turn, so it is cancelled and
    its chat forgotten on teardown, and the failing assertion is all it leaves.
    """
    response = await _submit(client, entmoot_url, workspace_id, body)
    if response.status_code == 202:
        _cancel_later(
            cleanup, client, entmoot_url, workspace_id, response.json()["execution_id"]
        )
        session_id = body["params"].get("session_id")
        if session_id:
            _forget_chat(cleanup, client, entmoot_url, workspace_id, session_id)
    return response


async def _start(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    body: dict,
    cleanup: Cleanup,
) -> str:
    """Submit an execution that must be accepted and return its id."""
    response = await _submit(client, entmoot_url, workspace_id, body)
    assert response.status_code == 202, response.text
    execution_id = response.json()["execution_id"]
    _cancel_later(cleanup, client, entmoot_url, workspace_id, execution_id)
    return execution_id


async def _create_chat(
    client: httpx.AsyncClient,
    entmoot_url: str,
    header_workspace: str,
    cleanup: Cleanup,
    /,
    **body: object,
) -> dict:
    """Create a chat with ``POST /chat`` in ``header_workspace``; delete it after.

    ``body`` is the request body, so a test can send a ``workspace_id`` in it.
    """
    response = await client.post(
        f"{entmoot_url}/chat", json=body, headers=_in(header_workspace)
    )
    assert response.status_code == 201, response.text
    chat = response.json()
    _forget_chat(cleanup, client, entmoot_url, header_workspace, chat["chat_id"])
    return chat


async def _get_chat(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, chat_id: str
) -> httpx.Response:
    """GET a chat with its messages in ``workspace_id``."""
    return await client.get(f"{entmoot_url}/chat/{chat_id}", headers=_in(workspace_id))


async def _listed_chat_ids(
    client: httpx.AsyncClient,
    entmoot_url: str,
    header_workspace: str,
    /,
    **params: str,
) -> set[str]:
    """The ids ``GET /chat`` lists for the caller in ``header_workspace``.

    ``params`` is the query string, so a test can send a ``workspace_id`` in it.
    """
    response = await client.get(
        f"{entmoot_url}/chat",
        params={"limit": 200, **params},
        headers=_in(header_workspace),
    )
    assert response.status_code == 200, response.text
    return {chat["chat_id"] for chat in response.json()["chats"]}


def _request_ids(chat: dict) -> list[str]:
    """The ids of a chat's request messages, oldest first."""
    return [m["message_id"] for m in chat["messages"] if m["kind"] == "request"]


async def _wait_for_request(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, chat_id: str
) -> str:
    """The id of the chat's first request, once the worker has started its turn.

    The worker records a turn's request as it starts the turn, before any model
    call, so this waits on the queue and never on an answer.
    """
    deadline = time.monotonic() + PERSIST_DEADLINE_S
    while time.monotonic() < deadline:
        response = await _get_chat(client, entmoot_url, workspace_id, chat_id)
        assert response.status_code == 200, response.text
        if requests := _request_ids(response.json()):
            return requests[0]
        await asyncio.sleep(POLL_INTERVAL_S)
    raise AssertionError(
        f"No request in chat {chat_id} within {PERSIST_DEADLINE_S}s: "
        "the worker never started its turn"
    )


async def _assert_chat_intact(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    chat: dict,
    *,
    requests: list[str],
) -> dict:
    """The owner still lists ``chat`` and reads it as made, with these requests."""
    response = await _get_chat(client, entmoot_url, workspace_id, chat["chat_id"])
    assert response.status_code == 200, response.text
    now = response.json()
    assert (now["title"], now["status"], now["metadata"]) == (
        chat["title"],
        chat["status"],
        chat["metadata"],
    )
    assert _request_ids(now) == requests
    assert chat["chat_id"] in await _listed_chat_ids(client, entmoot_url, workspace_id)
    return now


async def _execution_pages(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    *,
    limit: int,
    **filters: str,
) -> list[list[dict]]:
    """Every page ``GET /executions`` returns the caller, following its cursor."""
    pages: list[list[dict]] = []
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        params: dict[str, object] = {"limit": limit, **filters}
        if cursor:
            params["cursor"] = cursor
        response = await client.get(
            f"{entmoot_url}/executions", params=params, headers=_in(workspace_id)
        )
        assert response.status_code == 200, response.text
        body = response.json()
        pages.append(body["items"])
        cursor = body.get("next_cursor")
        if not body["has_more"] or not cursor:
            return pages
    raise AssertionError(f"GET /executions did not end within {MAX_PAGES} pages")


async def _executions(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, **filters: str
) -> list[dict]:
    """Every execution record the caller sees in ``workspace_id``."""
    pages = await _execution_pages(
        client, entmoot_url, workspace_id, limit=100, **filters
    )
    return [record for page in pages for record in page]


async def _sessions_queued(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, **filters: str
) -> set[str | None]:
    """The chat ids of the executions the caller has in ``workspace_id``."""
    records = await _executions(client, entmoot_url, workspace_id, **filters)
    return {record["session_id"] for record in records}


async def _status(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, execution_id: str
) -> str:
    """An execution's status as its starter reads it."""
    response = await client.get(
        f"{entmoot_url}/executions/{execution_id}/status", headers=_in(workspace_id)
    )
    assert response.status_code == 200, response.text
    return response.json()["status"]


async def _assert_reads_script_run(
    client: httpx.AsyncClient,
    who: str,
    entmoot_url: str,
    workspace_id: str,
    run_id: str,
    *,
    starter_id: str,
    script_id: str,
) -> None:
    """``who`` reads a script run's record, status and events, and lists it."""
    base = f"{entmoot_url}/executions/{run_id}"
    record = await client.get(base, headers=_in(workspace_id))
    assert record.status_code == 200, f"{who}: {record.text}"
    assert (record.json()["id"], record.json()["user_id"]) == (run_id, starter_id)
    assert record.json()["script_id"] == script_id
    status = await client.get(f"{base}/status", headers=_in(workspace_id))
    assert status.status_code == 200, f"{who}: {status.text}"
    assert status.json()["script_id"] == script_id
    events = await client.get(
        f"{base}/events", params={"format": "json"}, headers=_in(workspace_id)
    )
    assert events.status_code == 200, f"{who}: {events.text}"
    assert isinstance(events.json(), list)
    listed = await _executions(client, entmoot_url, workspace_id, script_id=script_id)
    assert run_id in {r["id"] for r in listed}, f"{who} does not list the run"


class TestAChatIsItsOwners:
    """Another person's chat answers 404 to every chat route, and stays as it was."""

    @pytest.mark.failure_mode
    @pytest.mark.timeout(240)
    async def test_a_colleague_cannot_read_rename_or_delete_the_owners_chat(
        self,
        authenticated_client: httpx.AsyncClient,
        colleagues: dict[str, httpx.AsyncClient],
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        cleanup: Cleanup,
    ) -> None:
        """A member's or viewer's GET, PUT and DELETE on the owner's chat are 404.

        The chat holds a turn, so a leak would show its messages. Afterwards the
        owner still lists it and reads it as it was, request included.
        """
        ws = shared_workspace.id
        chat = await _create_chat(
            authenticated_client,
            entmoot_url,
            ws,
            cleanup,
            title="Owner's analysis",
            metadata={"pinned": True},
        )
        await _start(
            authenticated_client,
            entmoot_url,
            ws,
            _turn(session_id=chat["chat_id"]),
            cleanup,
        )
        request_id = await _wait_for_request(
            authenticated_client, entmoot_url, ws, chat["chat_id"]
        )
        url = f"{entmoot_url}/chat/{chat['chat_id']}"

        for role, client in colleagues.items():
            attempts = {
                "GET": await client.get(url, headers=_in(ws)),
                "GET without messages": await client.get(
                    url, params={"with_messages": "false"}, headers=_in(ws)
                ),
                "PUT title": await client.put(
                    url, json={"title": "Taken"}, headers=_in(ws)
                ),
                "PUT status": await client.put(
                    url, json={"status": "deleted"}, headers=_in(ws)
                ),
                "PUT metadata": await client.put(
                    url, json={"metadata": {"taken": True}}, headers=_in(ws)
                ),
                "DELETE": await client.delete(url, headers=_in(ws)),
            }
            for attempt, response in attempts.items():
                _assert_not_found(response, CHAT_NOT_FOUND, f"{role} {attempt}")

        await _assert_chat_intact(
            authenticated_client, entmoot_url, ws, chat, requests=[request_id]
        )

    @pytest.mark.failure_mode
    async def test_a_colleagues_chat_list_never_shows_the_owners_chat(
        self,
        authenticated_client: httpx.AsyncClient,
        role_member_client: httpx.AsyncClient,
        role_viewer_client: httpx.AsyncClient,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        member_home_id: str,
        cleanup: Cleanup,
    ) -> None:
        """``GET /chat`` lists only the caller's chats in the request's workspace.

        A ``workspace_id`` query parameter changes nothing: named from the shared
        workspace it still hides the owner's chat, and named from the member's
        own workspace it does not reach into the shared one.
        """
        ws = shared_workspace.id
        owners = await _create_chat(
            authenticated_client, entmoot_url, ws, cleanup, title="Owner's chat"
        )
        members = await _create_chat(
            role_member_client, entmoot_url, ws, cleanup, title="Member's chat"
        )

        member_here = await _listed_chat_ids(
            role_member_client, entmoot_url, ws, workspace_id=ws
        )
        member_at_home = await _listed_chat_ids(
            role_member_client, entmoot_url, member_home_id, workspace_id=ws
        )
        viewer_here = await _listed_chat_ids(
            role_viewer_client, entmoot_url, ws, workspace_id=ws
        )
        owner_here = await _listed_chat_ids(authenticated_client, entmoot_url, ws)

        assert members["chat_id"] in member_here
        assert owners["chat_id"] not in member_here
        assert owners["chat_id"] not in viewer_here
        assert {owners["chat_id"], members["chat_id"]}.isdisjoint(member_at_home)
        assert owners["chat_id"] in owner_here
        assert members["chat_id"] not in owner_here

    @pytest.mark.failure_mode
    async def test_a_new_chat_lands_in_the_requests_workspace_whatever_the_body_says(
        self,
        role_member_client: httpx.AsyncClient,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        member_home_id: str,
        cleanup: Cleanup,
    ) -> None:
        """A ``workspace_id`` in ``POST /chat``'s body does not place the chat."""
        ws = shared_workspace.id
        chat = await _create_chat(
            role_member_client,
            entmoot_url,
            ws,
            cleanup,
            title="Planted",
            workspace_id=member_home_id,
        )
        _forget_chat(
            cleanup, role_member_client, entmoot_url, member_home_id, chat["chat_id"]
        )
        assert (chat["workspace_id"], chat["user_id"]) == (
            ws,
            shared_workspace.member_id,
        )

        here = await _get_chat(role_member_client, entmoot_url, ws, chat["chat_id"])
        assert here.status_code == 200, here.text
        elsewhere = await _get_chat(
            role_member_client, entmoot_url, member_home_id, chat["chat_id"]
        )
        _assert_not_found(elsewhere, CHAT_NOT_FOUND, "member in their own workspace")


class TestATurnNamesOnlyTheCallersChat:
    """``POST /executions`` admits a turn only on a chat the caller holds."""

    @pytest.mark.failure_mode
    async def test_a_colleagues_turn_into_the_owners_chat_is_refused(
        self,
        authenticated_client: httpx.AsyncClient,
        colleagues: dict[str, httpx.AsyncClient],
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        cleanup: Cleanup,
    ) -> None:
        """A member's or viewer's turn naming the owner's chat is 404.

        Nothing is queued for it and the owner's chat gains no message.
        """
        ws = shared_workspace.id
        chat = await _create_chat(
            authenticated_client, entmoot_url, ws, cleanup, title="Owner's chat"
        )

        for role, client in colleagues.items():
            refused = await _submit_refused(
                client,
                entmoot_url,
                ws,
                _turn(f"The {role} was here", session_id=chat["chat_id"]),
                cleanup,
            )
            _assert_not_found(refused, CHAT_NOT_FOUND, role)

        await asyncio.sleep(SETTLE_S)
        now = await _assert_chat_intact(
            authenticated_client, entmoot_url, ws, chat, requests=[]
        )
        assert now["messages"] == []
        for role, client in colleagues.items():
            queued = await _sessions_queued(client, entmoot_url, ws)
            assert chat["chat_id"] not in queued, f"the {role}'s turn was queued"

    @pytest.mark.failure_mode
    async def test_the_first_claimant_of_a_new_chat_id_holds_it(
        self,
        authenticated_client: httpx.AsyncClient,
        role_member_client: httpx.AsyncClient,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        cleanup: Cleanup,
    ) -> None:
        """Whoever sends a new chat id's first turn holds it; the other gets 404.

        Run both ways round: the owner first, then the member first.
        """
        ws = shared_workspace.id
        people = {
            "owner": (authenticated_client, shared_workspace.owner_id),
            "member": (role_member_client, shared_workspace.member_id),
        }

        for first, second in (("owner", "member"), ("member", "owner")):
            chat_id = _fresh_chat_id("fc")
            first_client, first_id = people[first]
            second_client, _ = people[second]
            prompt = f"{TURN_PROMPT} ({first})"
            _forget_chat(cleanup, first_client, entmoot_url, ws, chat_id)
            await _start(
                first_client,
                entmoot_url,
                ws,
                _turn(prompt, session_id=chat_id),
                cleanup,
            )

            late = await _submit_refused(
                second_client, entmoot_url, ws, _turn(session_id=chat_id), cleanup
            )
            _assert_not_found(late, CHAT_NOT_FOUND, f"{second} after {first}")

            held = await _get_chat(first_client, entmoot_url, ws, chat_id)
            assert held.status_code == 200, held.text
            assert (held.json()["user_id"], held.json()["title"]) == (first_id, prompt)
            _assert_not_found(
                await _get_chat(second_client, entmoot_url, ws, chat_id),
                CHAT_NOT_FOUND,
                f"{second} reading {first}'s chat",
            )
            queued = await _sessions_queued(second_client, entmoot_url, ws)
            assert chat_id not in queued, f"the {second}'s refused turn was queued"

    @pytest.mark.failure_mode
    async def test_two_first_turns_on_one_new_id_admit_exactly_one(
        self,
        authenticated_client: httpx.AsyncClient,
        role_member_client: httpx.AsyncClient,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        cleanup: Cleanup,
    ) -> None:
        """Two people racing first turns onto one new id: one 202, one 404."""
        ws = shared_workspace.id
        chat_id = _fresh_chat_id("race")
        clients = {"owner": authenticated_client, "member": role_member_client}
        user_ids = {
            "owner": shared_workspace.owner_id,
            "member": shared_workspace.member_id,
        }

        owner_answer, member_answer = await asyncio.gather(
            _submit(authenticated_client, entmoot_url, ws, _turn(session_id=chat_id)),
            _submit(role_member_client, entmoot_url, ws, _turn(session_id=chat_id)),
        )
        answers = {"owner": owner_answer, "member": member_answer}
        accepted = [who for who, answer in answers.items() if answer.status_code == 202]
        for who in accepted:
            execution_id = answers[who].json()["execution_id"]
            _cancel_later(cleanup, clients[who], entmoot_url, ws, execution_id)
            _forget_chat(cleanup, clients[who], entmoot_url, ws, chat_id)
        assert len(accepted) == 1, {
            who: (answer.status_code, answer.text) for who, answer in answers.items()
        }

        (winner,) = accepted
        (loser,) = set(clients) - {winner}
        _assert_not_found(answers[loser], CHAT_NOT_FOUND, f"{loser} in the race")
        held = await _get_chat(clients[winner], entmoot_url, ws, chat_id)
        assert held.status_code == 200, held.text
        assert held.json()["user_id"] == user_ids[winner]
        _assert_not_found(
            await _get_chat(clients[loser], entmoot_url, ws, chat_id),
            CHAT_NOT_FOUND,
            f"{loser} reading {winner}'s chat",
        )

    @pytest.mark.failure_mode
    async def test_a_user_of_another_workspace_cannot_reach_the_owners_chat(
        self,
        authenticated_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws2_workspace_id: str,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        cleanup: Cleanup,
    ) -> None:
        """From their own workspace an outsider's turn and reads are 404.

        Naming the owner's workspace instead is refused at the door, since they
        are not a member of it. The owner's chat is untouched either way.
        """
        ws = shared_workspace.id
        since = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        chat = await _create_chat(
            authenticated_client, entmoot_url, ws, cleanup, title="Owner's chat"
        )
        url = f"{entmoot_url}/chat/{chat['chat_id']}"
        home = _in(ws2_workspace_id)
        turn = await _submit_refused(
            ws2_client,
            entmoot_url,
            ws2_workspace_id,
            _turn("An outsider was here", session_id=chat["chat_id"]),
            cleanup,
        )

        attempts = {
            "turn": turn,
            "GET": await ws2_client.get(url, headers=home),
            "PUT": await ws2_client.put(url, json={"title": "Taken"}, headers=home),
            "DELETE": await ws2_client.delete(url, headers=home),
        }
        for attempt, response in attempts.items():
            _assert_not_found(response, CHAT_NOT_FOUND, f"outsider {attempt}")
        listed = await _listed_chat_ids(
            ws2_client, entmoot_url, ws2_workspace_id, workspace_id=ws
        )
        assert chat["chat_id"] not in listed
        trespass = await ws2_client.get(url, headers=_in(ws))
        assert trespass.status_code == 403, trespass.text

        await asyncio.sleep(SETTLE_S)
        now = await _assert_chat_intact(
            authenticated_client, entmoot_url, ws, chat, requests=[]
        )
        assert now["messages"] == []
        queued = await _sessions_queued(
            ws2_client, entmoot_url, ws2_workspace_id, start_time=since
        )
        assert chat["chat_id"] not in queued, "the outsider's turn was queued"

    @pytest.mark.failure_mode
    @pytest.mark.timeout(240)
    async def test_a_colleague_cannot_regenerate_the_owners_request(
        self,
        authenticated_client: httpx.AsyncClient,
        colleagues: dict[str, httpx.AsyncClient],
        role_member_client: httpx.AsyncClient,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        cleanup: Cleanup,
    ) -> None:
        """Regenerating the owner's request is refused in the owner's chat or one's own.

        In the owner's chat it is refused by the request check or the chat claim,
        whichever runs first. Borrowed into a new chat of the member's, the
        request check refuses it and the refused first turn claims no chat.
        Nothing is queued and the owner's chat keeps its one request.
        """
        ws = shared_workspace.id
        chat_id = _fresh_chat_id("rg")
        _forget_chat(cleanup, authenticated_client, entmoot_url, ws, chat_id)
        await _start(
            authenticated_client, entmoot_url, ws, _turn(session_id=chat_id), cleanup
        )
        request_id = await _wait_for_request(
            authenticated_client, entmoot_url, ws, chat_id
        )

        for role, client in colleagues.items():
            refused = await _submit_refused(
                client,
                entmoot_url,
                ws,
                _turn(session_id=chat_id, regenerate_request_id=request_id),
                cleanup,
            )
            assert refused.status_code in (404, 422), (
                f"{role}: {refused.status_code} {refused.text}"
            )

        borrowing_chat_id = _fresh_chat_id("rgm")
        borrowed = await _submit_refused(
            role_member_client,
            entmoot_url,
            ws,
            _turn(session_id=borrowing_chat_id, regenerate_request_id=request_id),
            cleanup,
        )
        assert borrowed.status_code == 422, borrowed.text
        _assert_not_found(
            await _get_chat(role_member_client, entmoot_url, ws, borrowing_chat_id),
            CHAT_NOT_FOUND,
            "member's refused first turn",
        )

        await asyncio.sleep(SETTLE_S)
        owner_chat = await _get_chat(authenticated_client, entmoot_url, ws, chat_id)
        assert owner_chat.status_code == 200, owner_chat.text
        assert _request_ids(owner_chat.json()) == [request_id]
        for role, client in colleagues.items():
            queued = await _sessions_queued(client, entmoot_url, ws)
            assert queued.isdisjoint({chat_id, borrowing_chat_id}), (
                f"the {role}'s refused regenerate was queued"
            )


class TestARunIsItsStarters:
    """Only a turn's starter reads, lists, cancels or steers it."""

    @pytest.mark.failure_mode
    async def test_no_one_else_reads_the_owners_turn(
        self,
        authenticated_client: httpx.AsyncClient,
        colleagues: dict[str, httpx.AsyncClient],
        ws2_client: httpx.AsyncClient,
        ws2_workspace_id: str,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        cleanup: Cleanup,
    ) -> None:
        """A colleague's or an outsider's record, status and events reads are 404."""
        ws = shared_workspace.id
        chat_id = _fresh_chat_id("rd")
        _forget_chat(cleanup, authenticated_client, entmoot_url, ws, chat_id)
        execution_id = await _start(
            authenticated_client, entmoot_url, ws, _turn(session_id=chat_id), cleanup
        )
        base = f"{entmoot_url}/executions/{execution_id}"
        readers = {
            **{role: (client, ws) for role, client in colleagues.items()},
            "outsider": (ws2_client, ws2_workspace_id),
        }

        for who, (client, home) in readers.items():
            _assert_not_found(
                await client.get(base, headers=_in(home)),
                f"Execution '{execution_id}' not found",
                f"{who} record",
            )
            _assert_not_found(
                await client.get(f"{base}/status", headers=_in(home)),
                EXECUTION_NOT_FOUND,
                f"{who} status",
            )
            _assert_not_found(
                await client.get(
                    f"{base}/events", params={"format": "json"}, headers=_in(home)
                ),
                EXECUTION_NOT_FOUND,
                f"{who} events",
            )

        record = await authenticated_client.get(base, headers=_in(ws))
        assert record.status_code == 200, record.text
        assert (record.json()["id"], record.json()["user_id"]) == (
            execution_id,
            shared_workspace.owner_id,
        )
        events = await authenticated_client.get(
            f"{base}/events", params={"format": "json"}, headers=_in(ws)
        )
        assert events.status_code == 200, events.text

    @pytest.mark.failure_mode
    async def test_a_colleagues_execution_list_never_holds_the_owners_turn(
        self,
        authenticated_client: httpx.AsyncClient,
        role_member_client: httpx.AsyncClient,
        role_viewer_client: httpx.AsyncClient,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        owner_script: str,
        cleanup: Cleanup,
    ) -> None:
        """Page by page, a colleague lists their own runs and script runs only.

        The owner has a turn and a script run, the member a turn. Walking one
        record per page, neither colleague ever meets the owner's turn and every
        record they meet is theirs or a script run; the owner lists their own
        two and not the member's turn.
        """
        ws = shared_workspace.id
        owner_chat, member_chat = _fresh_chat_id("lo"), _fresh_chat_id("lm")
        _forget_chat(cleanup, authenticated_client, entmoot_url, ws, owner_chat)
        _forget_chat(cleanup, role_member_client, entmoot_url, ws, member_chat)
        owner_turn = await _start(
            authenticated_client,
            entmoot_url,
            ws,
            _turn(session_id=owner_chat),
            cleanup,
        )
        owner_run = await _start(
            authenticated_client, entmoot_url, ws, _script_run(owner_script), cleanup
        )
        member_turn = await _start(
            role_member_client, entmoot_url, ws, _turn(session_id=member_chat), cleanup
        )
        readers = {
            "member": (role_member_client, shared_workspace.member_id),
            "viewer": (role_viewer_client, shared_workspace.viewer_id),
        }

        pages = {
            role: await _execution_pages(client, entmoot_url, ws, limit=1)
            for role, (client, _) in readers.items()
        }
        assert len(pages["member"]) >= 2, pages["member"]
        for role, (_, user_id) in readers.items():
            seen = [record for page in pages[role] for record in page]
            assert seen, f"the {role} lists nothing, not even the script run"
            assert owner_turn not in {r["id"] for r in seen}, (
                f"the {role} listed the owner's turn"
            )
            assert all(r["user_id"] == user_id or r["script_id"] for r in seen), (
                f"the {role} listed someone else's turn: {seen}"
            )

        owners = {
            r["id"] for r in await _executions(authenticated_client, entmoot_url, ws)
        }
        assert {owner_turn, owner_run} <= owners
        assert member_turn not in owners

    @pytest.mark.failure_mode
    async def test_a_colleague_cannot_cancel_or_steer_the_owners_turn(
        self,
        authenticated_client: httpx.AsyncClient,
        colleagues: dict[str, httpx.AsyncClient],
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        cleanup: Cleanup,
    ) -> None:
        """Cancel, UI-state report and map-snapshot reply are 404 to a colleague.

        The owner's turn is not stopped by any of it.
        """
        ws = shared_workspace.id
        chat_id = _fresh_chat_id("ct")
        _forget_chat(cleanup, authenticated_client, entmoot_url, ws, chat_id)
        execution_id = await _start(
            authenticated_client, entmoot_url, ws, _turn(session_id=chat_id), cleanup
        )
        base = f"{entmoot_url}/executions/{execution_id}"

        for role, client in colleagues.items():
            attempts = {
                "cancel": await client.post(f"{base}/cancel", headers=_in(ws)),
                "UI-state report": await client.put(
                    f"{base}/ui-state",
                    json={"applied_ui_actions": 1, "state": {"maps": []}},
                    headers=_in(ws),
                ),
                "map-snapshot reply": await client.post(
                    f"{base}/map-snapshots/{uuid.uuid4().hex}",
                    json=_image(),
                    headers=_in(ws),
                ),
            }
            for attempt, response in attempts.items():
                _assert_not_found(response, EXECUTION_NOT_FOUND, f"{role} {attempt}")

        status = await _status(authenticated_client, entmoot_url, ws, execution_id)
        assert status not in STOPPED, f"a colleague stopped the owner's turn: {status}"


class TestScriptRunsAreTheWorkspacesHistory:
    """Running a script needs its grant; its runs are read by the whole workspace."""

    @pytest.mark.failure_mode
    async def test_a_viewer_cannot_run_a_script(
        self,
        authenticated_client: httpx.AsyncClient,
        role_viewer_client: httpx.AsyncClient,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        owner_script: str,
        cleanup: Cleanup,
    ) -> None:
        """A viewer's token holds no ``execute`` scope: the run is refused before
        its grant is asked, with a 403, and nothing runs."""
        ws = shared_workspace.id
        refused = await _submit_refused(
            role_viewer_client, entmoot_url, ws, _script_run(owner_script), cleanup
        )
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == "Missing required scope: execute"

        await asyncio.sleep(SETTLE_S)
        for who, client in (
            ("owner", authenticated_client),
            ("viewer", role_viewer_client),
        ):
            runs = await _executions(client, entmoot_url, ws, script_id=owner_script)
            assert runs == [], f"the {who} sees a run the viewer was refused: {runs}"

    async def test_a_members_run_of_the_owners_script_is_read_by_the_owner(
        self,
        authenticated_client: httpx.AsyncClient,
        role_member_client: httpx.AsyncClient,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        owner_script: str,
        cleanup: Cleanup,
    ) -> None:
        """A member may run the owner's script, and the owner reads that run."""
        ws = shared_workspace.id
        run_id = await _start(
            role_member_client, entmoot_url, ws, _script_run(owner_script), cleanup
        )

        await _assert_reads_script_run(
            authenticated_client,
            "owner",
            entmoot_url,
            ws,
            run_id,
            starter_id=shared_workspace.member_id,
            script_id=owner_script,
        )

    async def test_a_viewer_reads_the_owners_script_run(
        self,
        authenticated_client: httpx.AsyncClient,
        role_viewer_client: httpx.AsyncClient,
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        owner_script: str,
        cleanup: Cleanup,
    ) -> None:
        """A viewer, who may not run the script, still reads the owner's run of it."""
        ws = shared_workspace.id
        run_id = await _start(
            authenticated_client, entmoot_url, ws, _script_run(owner_script), cleanup
        )

        await _assert_reads_script_run(
            role_viewer_client,
            "viewer",
            entmoot_url,
            ws,
            run_id,
            starter_id=shared_workspace.owner_id,
            script_id=owner_script,
        )

    @pytest.mark.failure_mode
    async def test_a_colleague_cannot_cancel_the_owners_script_run(
        self,
        authenticated_client: httpx.AsyncClient,
        colleagues: dict[str, httpx.AsyncClient],
        entmoot_url: str,
        shared_workspace: SharedWorkspace,
        owner_script: str,
        cleanup: Cleanup,
    ) -> None:
        """Reading a script run is shared; cancelling it stays its starter's."""
        ws = shared_workspace.id
        run_id = await _start(
            authenticated_client, entmoot_url, ws, _script_run(owner_script), cleanup
        )

        for role, client in colleagues.items():
            _assert_not_found(
                await client.post(
                    f"{entmoot_url}/executions/{run_id}/cancel", headers=_in(ws)
                ),
                EXECUTION_NOT_FOUND,
                f"{role} cancel",
            )

        status = await _status(authenticated_client, entmoot_url, ws, run_id)
        assert status not in STOPPED, f"a colleague stopped the owner's run: {status}"
