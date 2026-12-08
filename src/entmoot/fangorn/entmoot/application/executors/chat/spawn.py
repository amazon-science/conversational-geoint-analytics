"""Spawn tool for chat — workers described per call, plus a few named roles.

The lead agent inlines everything per-call: the goal in plain English, which SDK
scopes the worker should get, and (optionally) a custom system prompt. A task
naming a role in ``roles.SPAWN_ROLES`` instead gets that role's fixed scopes and
instructions, and the lead supplies only its goal. Each task
in one ``spawn`` call runs concurrently on its own asyncio task with its own
OpenTelemetry root context, which keeps Strands' per-cycle spans from corrupting
each other across tasks.

Worker events stream straight to the shared :class:`EventBuffer` via the
injected ``publish`` callback, tagged with ``source=<role>`` and an
execution-unique ``source_id`` (``<role>#<ordinal>``) so the UI can keep each
worker's sub-stream in its own box — even for duplicate roles across spawn
rounds. Each sub-stream is bracketed by ``WorkerStartEvent``/``WorkerEndEvent``.
The tool returns a compact JSON summary the lead reasons over.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any

from strands import Agent, tool

from fangorn.entmoot.application.executors.chat.context_util import (
    with_platform_context,
)
from fangorn.entmoot.application.executors.chat.roles import MODEL_BUILDER, SPAWN_ROLES
from fangorn.entmoot.application.executors.chat.skills_util import (
    build_chat_skills_plugin,
    skill_scoped_namespaces,
)
from fangorn.entmoot.application.executors.worker_substream import (
    SpawnBudget,
    run_worker_substream,
)
from fangorn.entmoot.domain.call_log_outputs import harvest_worker_datasets
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.execution import ToolErrorSummary
from fangorn.entmoot.domain.models.llm import ModelSelector
from fangorn.entmoot.domain.models.sandbox import SandboxConfig, TurnStop
from fangorn.entmoot.domain.models.spawn import ChatSpawnTask, SpawnRole, WorkerResult
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import describe_scoped_catalog
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection
    from concurrent.futures import ThreadPoolExecutor

    from fangorn.entmoot.domain.interfaces import ILLMModelFactory
    from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
    from fangorn.heartwood.streaming.events import BaseEvent

    PublishFn = Callable[[BaseEvent], Awaitable[None]]


_ROLE_PATTERN = re.compile(r"^[a-zA-Z0-9_\-]{1,40}$")

# Goal preview carried on WorkerStartEvent for the UI box label (the full goal
_GOAL_PREVIEW = 200


_SKILLS_GUIDANCE = (
    "You also have skills(skill_name): load an on-demand playbook. If your goal "
    "matches a skill listed in <available_skills>, activate it and read the "
    "playbook BEFORE writing code for that work — it carries the correct "
    "methodology, call sequence and required input columns. Calling those "
    "methods from memory is the main cause of thrashing analyses.\n"
)


_SPAWN_SUMMARY = """Spawn free-form worker subagents in parallel.

Each worker runs as a fresh chat agent with its own notebook sandbox.
Use this to decompose a chat turn: run independent research strands,
compare two analyses, or pipeline a long task. Workers stream their
own events into the conversation tagged with their role; you get
back each worker's summary plus the datasets it made.
"""

_SPAWN_BUDGET = """
One response runs at most {max_workers} workers in all. A call asking for more
than remain runs none and says how many remain.
"""

_SPAWN_ROLES_INTRO = """
Named roles come with their own tools and instructions. Pass the role
as `role` and only a `goal`; `sdk_scopes` and `system_prompt` are
ignored for it.
"""

_SPAWN_ARGS = """
Args:
    tasks: A list of task descriptors. Each is a dict with:
        - role (str, required): Short kebab-case label, e.g.
          "researcher", "geo-analyst"{role_example}. Used in
          event tagging.
        - goal (str, required): Self-contained instructions in
          plain English. The worker sees ONLY this — not your
          reasoning, not the user's original message.
        - sdk_scopes (list[str], optional): SDK namespaces the
          worker should get inside execute_python. Defaults to
          ALL allowed scopes when omitted.{role_scope_note} A scope
          that is not available is dropped and listed in the result;
          a worker left with none of the scopes it asked for is skipped.
        - system_prompt (str, optional): Replace the default
          worker system prompt entirely. Use when the worker
          needs persona/style instructions beyond just the goal.

Returns:
    JSON ``{{"workers": [...]}}``, one entry per task, in order. Each has
    role, goal, status, summary|error|reason, datasets, datasets_omitted.
    status is completed, incomplete (the worker's last model stop was not
    clean: its summary may be cut short), stopped (hard-stopped; see
    stop_reason; summary is partial), failed, or skipped (it never ran;
    see reason). When present, tool_errors says how many of the worker's SDK
    calls errored, which tools, and the first error, and
    requested_scopes, granted_scopes and dropped_scopes show scopes cut.
    Each entry in ``datasets`` describes a dataset the worker's SDK calls
    persisted, in creation order: it starts ``[<id>] <title>`` and lists its
    SQL table and columns. Pass the id straight into your next SDK call, or
    query the table with SQL — do not search the workspace for it by title
    or rebuild it. ``datasets_omitted`` counts persisted outputs left
    unlisted (past the cap, or an unreadable receipt); only those need
    ``workspace.find``.
"""


def _spawn_description(roles: list[SpawnRole], max_workers: int) -> str:
    """The spawn tool's docstring, naming only the roles that can run here.

    A role whose scopes are unavailable is left out, so the lead is never told
    about a worker it cannot get.

    Args:
        roles: The named roles whose scopes are all active in this session.
        max_workers: The response's worker budget, which the lead is told.

    Returns:
        The docstring Strands turns into the tool description.
    """
    text = _SPAWN_SUMMARY + _SPAWN_BUDGET.format(max_workers=max_workers)
    if roles:
        text += (
            _SPAWN_ROLES_INTRO
            + "\n".join(f'- "{r.name}": {r.description}' for r in roles)
            + "\n"
        )
    args = _SPAWN_ARGS.format(
        role_example=", or a named role" if roles else "",
        role_scope_note=(
            " A scope that belongs to a named role is refused." if roles else ""
        ),
    )
    return text + args


def _normalize_role(raw: str, index: int) -> str:
    """Sanitize a free-form role string; fall back to ``worker-<i>`` on garbage."""
    candidate = (raw or "").strip()
    if _ROLE_PATTERN.match(candidate):
        return candidate
    return f"worker-{index}"


def _default_worker_prompt(role: str) -> str:
    """The system prompt a worker gets when its task doesn't override one."""
    return (
        f"You are a chat worker subagent (role: {role}). Your tools:\n"
        "  - execute_python(code, description): run Python in a persistent "
        "notebook namespace with the SDK pre-imported.\n\n"
        "Work in code. SDK calls that produce or reference a workspace object "
        "return a WorkspaceObject handle (its repr shows id, title, row count, "
        "and column names) — chain on it and pass it straight into other SDK "
        "calls. Discover tools by introspection like any Python library: "
        "dir(X) lists them, reach for the natural word (X.earthquakes resolves "
        "via the tool's own description), help(X.<name>) documents one — never "
        "guess a name. Two namespaces: data.sources (external data; returns a "
        "chainable WorkspaceObject) and capabilities (deployed ML models; "
        "capabilities.<name>(field=value) returns a prediction).\n\n"
        "You see only the goal handed to you — not the parent conversation. "
        "Every dataset your SDK calls create is handed back to the parent "
        "automatically, by id, so it can use them directly — never paste rows "
        "or tables into your answer. Do the work, then write a concise final "
        "answer in plain text: what you found, and which of your datasets (by "
        "title) hold the result."
    )


def _worker_system_prompt(
    task: ChatSpawnTask,
    *,
    agent_context: AgentContext,
    skills_available: bool,
    catalog_description_max_chars: int,
) -> str:
    """Assemble a worker's system prompt: its goal, its SDK catalogue, its skills.

    Scopes documented by a skill are left OUT of the catalogue, mirroring the
    lead: those signatures ride with the matching playbook, so listing them here
    would send the same catalogue twice — once unasked in every prompt, and again
    inside the skill the worker is told to activate.

    The skills guidance is appended here rather than written into
    ``_default_worker_prompt`` so a task's custom ``system_prompt`` receives it
    too, and only when skills actually loaded, so a worker whose scopes matched
    none is never told to call a tool it does not have.

    Args:
        task: The worker's descriptor — goal, granted scopes, system prompt.
        agent_context: The workspace's platform skills and context blocks.
        skills_available: Whether this worker was given the skills plugin.
        catalog_description_max_chars: Per-verb catalogue description budget.

    Returns:
        The assembled system prompt.
    """
    core_scopes = frozenset(task.scopes) - skill_scoped_namespaces(
        agent_context.skills, task.scopes, for_worker=True
    )
    sdk_reference = describe_scoped_catalog(core_scopes, catalog_description_max_chars)

    prompt = with_platform_context(task.system_prompt, agent_context.context_blocks)
    if sdk_reference:
        prompt = f"{prompt}\n\nSDK reference for this worker:\n{sdk_reference}\n"
    if skills_available:
        prompt = f"{prompt}\n\n{_SKILLS_GUIDANCE}"
    return prompt


def _skipped(role: str, goal: str, reason: str) -> WorkerResult:
    """A result for a task that never ran, carrying why."""
    return WorkerResult(role=role, goal=goal, status="skipped", reason=reason)


def _normalize_tasks(
    tasks: list[dict],
    allowed_scopes: list[str],
    role_scopes: frozenset[str] = frozenset(),
    cluster_failed_build: str | None = None,
) -> list[ChatSpawnTask | WorkerResult]:
    """Validate the lead's free-form task dicts into typed tasks.

    Every input task yields exactly one entry, in order: a runnable
    :class:`ChatSpawnTask`, or a ``skipped`` :class:`WorkerResult` saying why it
    will not run, so the lead never has to infer a missing worker.

    A task without a usable ``goal`` is skipped: the goal IS the worker's whole
    prompt, so there is nothing to run without one. Requested scopes are
    intersected with ``allowed_scopes``, so the lead cannot widen a worker past
    its own grant; the scopes cut are recorded on the task, and a task left
    with none of the scopes it asked for is skipped rather than run without them.

    A task naming a role in ``SPAWN_ROLES`` ignores the lead's scopes and prompt
    and gets the role's. It may draw on ``role_scopes`` too, and is skipped when
    any of its scopes is unavailable, since it could not do its job without it.
    A free-form task asking for a role-only scope is skipped, and so is a
    model-builder while ``cluster_failed_build`` names a build the cluster failed.
    """
    allowed = set(allowed_scopes)
    normalized: list[ChatSpawnTask | WorkerResult] = []
    for i, task in enumerate(tasks):
        if not isinstance(task, dict):
            normalized.append(
                _skipped(f"worker-{i}", "", "task is not an object with a 'goal'")
            )
            continue
        goal = str(task.get("goal", "")).strip()
        role = _normalize_role(str(task.get("role", "")), i)
        if not goal:
            normalized.append(_skipped(role, "", "task has no 'goal'"))
            continue

        named = SPAWN_ROLES.get(role)
        if named is not None:
            active = allowed | role_scopes
            if not named.is_available(active):
                missing = ", ".join(repr(s) for s in named.scopes if s not in active)
                normalized.append(
                    _skipped(
                        role,
                        goal,
                        f"role {role!r} needs scope {missing}, which is unavailable "
                        "in this session",
                    )
                )
                continue
            if named is MODEL_BUILDER and cluster_failed_build:
                normalized.append(
                    _skipped(role, goal, _cluster_failure_refusal(cluster_failed_build))
                )
                continue
            normalized.append(
                ChatSpawnTask(
                    role=role,
                    goal=goal,
                    scopes=list(named.scopes),
                    system_prompt=f"{_default_worker_prompt(role)}\n\n{named.brief}",
                )
            )
            continue

        refusal = _role_scope_refusal(task, role_scopes)
        if refusal is not None:
            normalized.append(_skipped(role, goal, refusal))
            continue

        requested = task.get("sdk_scopes")
        requested_scopes: list[str] | None = None
        dropped: list[str] = []
        if isinstance(requested, list) and requested:
            requested_scopes = [str(s).strip() for s in requested if str(s).strip()]
            scopes = [s for s in requested_scopes if s in allowed]
            dropped = [s for s in requested_scopes if s not in allowed]
            if requested_scopes and not scopes:
                normalized.append(
                    _skipped(
                        role,
                        goal,
                        f"none of the requested scopes {requested_scopes} is "
                        f"available. Allowed: {sorted(allowed)}",
                    )
                )
                continue
        else:
            scopes = list(allowed_scopes)

        prompt = task.get("system_prompt")
        normalized.append(
            ChatSpawnTask(
                role=role,
                goal=goal,
                scopes=scopes,
                requested_scopes=requested_scopes,
                dropped_scopes=dropped,
                system_prompt=(
                    str(prompt).strip()
                    if isinstance(prompt, str) and prompt.strip()
                    else _default_worker_prompt(role)
                ),
            )
        )
    return normalized


def _role_scope_refusal(task: dict, role_scopes: frozenset[str]) -> str | None:
    """Why a free-form task may not hold a scope only a named role may have.

    Filtering the scope out instead would start a worker without it and with no
    reason why, and both agents then conclude the scope does not exist.
    """
    requested = task.get("sdk_scopes")
    if not isinstance(requested, list):
        return None
    for scope in (str(s).strip() for s in requested):
        if scope not in role_scopes:
            continue
        role = next(r.name for r in SPAWN_ROLES.values() if scope in r.scopes)
        return (
            f"The {scope!r} scope is given only to the {role!r} role. Spawn "
            f'{{"role": "{role}", "goal": ...}} and leave out sdk_scopes.'
        )
    return None


def _cluster_failure_refusal(build_id: str | None) -> str:
    """Why a model-builder is refused in a turn that read a cluster-failed build.

    Another build would fail the same way, so the user decides whether to try
    again. Their reply starts the next turn, where a builder may be spawned.
    """
    return (
        f"Build {build_id} failed because of the cluster, not its spec, "
        "and another build would fail the same way. Tell the user what "
        "failed and ask whether to try again; spawn the model-builder in "
        "a later turn if they say so."
    )


def _refusal(error: str) -> str:
    """A spawn result that ran nothing, carrying the reason for the lead."""
    return json.dumps({"workers": [], "error": error})


def _no_valid_tasks_message(allowed_scopes: list[str]) -> str:
    return (
        "No worker was started; see each skipped entry's reason. Each task "
        "needs at least a 'goal' (plain-English instructions "
        "for the worker). Optional fields: role, sdk_scopes, system_prompt. "
        f"Allowed sdk_scopes: {sorted(allowed_scopes)}."
    )


def _budget_message(budget: SpawnBudget) -> str:
    return (
        f"Spawn budget reached ({budget.rounds} rounds, {budget.workers} "
        "workers). Do NOT spawn again — synthesize from what you already have "
        "and answer the user directly."
    )


def _too_many_message(asked: int, left: int) -> str:
    return (
        f"This spawn asks for {asked} workers but {left} remain this response, "
        "so none ran. Spawn at most that many: merge related tasks into one, or "
        "do the smallest yourself."
    )


def _lead_view(result: WorkerResult) -> dict[str, Any]:
    """A worker result as the lead reads it: each dataset as its agent summary.

    ``WorkspaceRef.context`` is the projection heartwood defines for agents — id,
    title, SQL table, columns, dimensions — and leaves out the storage location.
    Fields that carry nothing for this worker (no stop reason, no tool errors,
    no stripped scopes) are left out, so a clean worker costs the lead no tokens.
    """
    view = result.model_dump(exclude={"datasets"})
    for key in ("reason", "stop_reason", "tool_errors"):
        if view[key] is None:
            del view[key]
    if not view["dropped_scopes"]:
        for key in ("requested_scopes", "granted_scopes", "dropped_scopes"):
            del view[key]
    view["datasets"] = [ref.context for ref in result.datasets]
    return view


def _build_worker_agent(
    task: ChatSpawnTask,
    pool: ThreadPoolExecutor,
    namespaces: dict[str, Any],
    *,
    sandbox_factory: SandboxFactory,
    llm_model_factory: ILLMModelFactory,
    model_selector: ModelSelector,
    worker_sandbox_config: SandboxConfig,
    catalog_description_max_chars: int,
    agent_context: AgentContext,
) -> tuple[Agent, Callable[[], TurnStop | None]]:
    """Construct a chat worker Agent (the free-form, inline flavor).

    See ``_worker_system_prompt`` for how the prompt is assembled. Workers share
    the conversation's notes board, attributed by role — that is how a worker's
    findings reach the lead in full rather than compressed into a summary.

    The skills plugin is built per worker, not shared: it rewrites each skill's
    instructions with that scope's SDK reference, so one instance across workers
    holding different grants would hand a worker another's catalogue.

    Returns ``(agent, must_stop)`` — the predicate scoped to THIS worker's own
    invoker, so its hard-stop can't fire on a sibling's exhausted budget or
    retried refusal (they share the factory).
    """
    execute_python = sandbox_factory.create_execute_python_tool(
        sandbox_config=worker_sandbox_config,
        sdk_namespaces=namespaces,
        thread_pool=pool,
    )
    skills_plugin = build_chat_skills_plugin(
        agent_context.skills, task.scopes, for_worker=True
    )
    agent = Agent(
        name=task.role,
        model=llm_model_factory.create_model(model_selector),
        tools=[execute_python],
        system_prompt=_worker_system_prompt(
            task,
            agent_context=agent_context,
            skills_available=skills_plugin is not None,
            catalog_description_max_chars=catalog_description_max_chars,
        ),
        callback_handler=None,
        plugins=[skills_plugin] if skills_plugin else None,
    )
    return agent, (lambda: sandbox_factory.stop_reason_for(namespaces))


def create_chat_spawn_tool(
    *,
    sandbox_factory: SandboxFactory,
    llm_model_factory: ILLMModelFactory,
    model_selector: ModelSelector,
    publish: PublishFn,
    session_id: str,
    response_id: str,
    allowed_scopes: list[str],
    worker_sandbox_config: SandboxConfig,
    max_parallel: int,
    max_rounds: int,
    max_total_workers: int,
    summary_tail: int,
    max_handed_back_datasets: int,
    catalog_description_max_chars: int,
    tool_error_max_tools: int,
    tool_error_detail_max_chars: int,
    agent_context: AgentContext,
    role_scopes: Collection[str] = (),
    cluster_failure: Callable[[], str | None] | None = None,
) -> Any:
    """Create the chat lead's ``spawn`` Strands tool.

    The returned tool fans out free-form goal-scoped workers concurrently.
    Each task in one call describes the worker inline: a goal, the SDK
    namespaces it should get (a subset of ``allowed_scopes``), and an
    optional system prompt overriding the default worker prompt.

    Args:
        sandbox_factory: Shared per-request sandbox factory; the per-worker
            invokers it builds aggregate via ``drain_call_logs``.
        llm_model_factory: Provider factory used to build the worker model.
        model_selector: Execution-scoped routing session shared with the lead.
        publish: ``EventBuffer.publish`` — workers push source-tagged events
            through it directly.
        session_id / response_id: Stream correlation ids.
        allowed_scopes: Allowlist of SDK scope names the lead may grant to
            workers (per ``EntmootConfig.chat_sandbox_sdk_scopes``).
        worker_sandbox_config: Sandbox config applied to every worker.
        max_parallel / max_rounds / max_total_workers: Spawn budget backstops.
        summary_tail: Trim each worker's content stream to this many trailing
            chars for the summary handed back to the lead.
        max_handed_back_datasets: Most datasets one worker hands back.
        catalog_description_max_chars: Per-verb catalogue description budget,
            applied to every worker prompt the same way the lead applies it.
        tool_error_max_tools / tool_error_detail_max_chars: Caps on each worker's
            ``tool_errors`` summary, the same ones the lead's own summary uses.
        agent_context: The workspace's platform skills and context blocks,
            fetched once by the lead and shared by every worker.
        role_scopes: Active scopes that only a named role may receive, beyond
            ``allowed_scopes``. A role that needs one absent here never runs,
            and a call whose free-form task asks for one is refused.
        cluster_failure: The build the lead found, this turn, failed because of
            the cluster. While it returns one, a model-builder is refused.

    Returns:
        A Strands ``@tool`` named ``spawn``.
    """
    available_roles = [
        role
        for role in SPAWN_ROLES.values()
        if role.is_available([*allowed_scopes, *role_scopes])
    ]
    semaphore = asyncio.Semaphore(max_parallel)
    budget = SpawnBudget(max_rounds=max_rounds, max_total_workers=max_total_workers)

    async def _run_worker(task: ChatSpawnTask, source_id: str) -> WorkerResult:
        """Build the worker, then delegate the isolated-substream mechanics
        (OTEL, streaming, per-worker budget hard-stop, teardown) to
        ``run_worker_substream``.

        Brackets each worker's sub-stream with ``WorkerStartEvent``/
        ``WorkerEndEvent`` and stamps an execution-unique ``source_id`` on every
        event so the UI keeps each worker — even duplicate roles across rounds —
        in its own box. The shared helper preserves a nested event's own
        ``source`` (parent tool lineage) and only assigns the role when unset.

        Once the worker ends — completed, failed or stopped — the datasets its
        calls returned are attached to its result, so the lead can use them by
        id rather than search the workspace for them or rebuild them.
        """
        built: dict[str, dict[str, Any]] = {}

        def _build(
            pool: ThreadPoolExecutor,
        ) -> tuple[Agent, Callable[[], TurnStop | None]]:
            namespaces = sandbox_factory.build_namespaces(
                task.scopes, notes_author=task.role
            )
            built["namespaces"] = namespaces
            return _build_worker_agent(
                task,
                pool,
                namespaces,
                sandbox_factory=sandbox_factory,
                llm_model_factory=llm_model_factory,
                model_selector=model_selector,
                worker_sandbox_config=worker_sandbox_config,
                catalog_description_max_chars=catalog_description_max_chars,
                agent_context=agent_context,
            )

        result = await run_worker_substream(
            role=task.role,
            goal=task.goal,
            build_agent=_build,
            publish=publish,
            semaphore=semaphore,
            stream_corr_id=session_id,
            response_id=response_id,
            summary_tail=summary_tail,
            source_id=source_id,
        )
        namespaces = built.get("namespaces")
        update: dict[str, Any] = {
            "requested_scopes": task.requested_scopes,
            "granted_scopes": task.scopes,
            "dropped_scopes": task.dropped_scopes,
        }
        if namespaces is not None:
            call_log = sandbox_factory.call_log_for(namespaces)
            datasets, omitted = harvest_worker_datasets(
                call_log, max_handed_back_datasets
            )
            update.update(
                datasets=datasets,
                datasets_omitted=omitted,
                tool_errors=ToolErrorSummary.from_call_log(
                    call_log,
                    max_tools=tool_error_max_tools,
                    detail_max_chars=tool_error_detail_max_chars,
                ),
            )
        return result.model_copy(update=update)

    async def spawn(tasks: list[dict]) -> str:
        normalized = _normalize_tasks(
            tasks,
            allowed_scopes,
            frozenset(role_scopes),
            cluster_failure() if cluster_failure is not None else None,
        )
        runnable = [t for t in normalized if isinstance(t, ChatSpawnTask)]
        skipped = {
            i: t for i, t in enumerate(normalized) if isinstance(t, WorkerResult)
        }
        if not runnable:
            return json.dumps({
                "workers": [_lead_view(t) for t in skipped.values()],
                "error": _no_valid_tasks_message(allowed_scopes),
            })

        if budget.exhausted or len(runnable) > budget.workers_left:
            logger.info(
                "Chat spawn refused — over the response's spawn budget",
                response_id=response_id,
                rounds=budget.rounds,
                workers=budget.workers,
                asked=len(runnable),
            )
            message = (
                _budget_message(budget)
                if budget.exhausted
                else _too_many_message(len(runnable), budget.workers_left)
            )
            return json.dumps({
                "workers": [
                    _lead_view(
                        _skipped(t.role, t.goal, message)
                        if isinstance(t, ChatSpawnTask)
                        else t
                    )
                    for t in normalized
                ],
                "error": message,
            })

        ordinal_base = budget.charge(len(runnable))

        logger.info(
            "Chat lead spawning workers",
            response_id=response_id,
            count=len(runnable),
            skipped=len(skipped),
            roles=[t.role for t in runnable],
            round=budget.rounds,
            total_workers=budget.workers,
        )

        ran = iter(
            await asyncio.gather(
                *(
                    _run_worker(t, f"{t.role}#{ordinal_base + i + 1}")
                    for i, t in enumerate(runnable)
                )
            )
        )
        # One entry per input task, in the lead's order.
        results = [
            skipped[i] if i in skipped else next(ran) for i in range(len(normalized))
        ]
        return json.dumps({"workers": [_lead_view(r) for r in results]})

    spawn.__doc__ = _spawn_description(available_roles, max_total_workers)
    return tool(spawn)


__all__ = ["ChatSpawnTask", "create_chat_spawn_tool"]
