/**
 * Entmoot service client — chat sessions, message streaming, agents, and
 * platform administration (LLM routing, tool controls, skills, context,
 * system prompt).
 */

import type { ServiceClient } from "./http";
import type {
    ChatSession,
    ChatListResponse,
    CreateChatRequest,
    ListChatsOptions,
    UpdateChatRequest,
} from "../types/message";
import type { StreamingEvent } from "../types/streaming";
import type {
    Agent,
    AgentCreateRequest,
    AgentUpdateRequest,
    ExecutionRecord,
    ExecutionListOptions,
} from "../types/agent";
import type { PaginatedResponse } from "../types/pagination";
import type { Script, ScriptContent, ScriptSummary } from "../types/script";
import type {
    DiscoveredModel,
    LLMSettings,
    LLMSettingsHistoryEntry,
    LLMSettingsUpdateRequest,
    ModelDiscoveryRegionScope,
    ModelDiscoveryStatus,
    ModelRef,
    ModelTestResult,
} from "../types/llm-admin";
import type {
    ToolControlSettings,
    ToolControlUpdateRequest,
} from "../types/tool-admin";
import type { Alert, AlertSummary } from "../types/alert";
import type {
    ContextBlock,
    ContextBlockCreate,
    ContextBlockPatch,
    Skill,
    SkillCreate,
    SkillPatch,
    SkillReset,
    SystemPrompt,
    SystemPromptReset,
    SystemPromptUpdate,
} from "../types/agent-context";
import type {
    WorkspaceSkill,
    WorkspaceSkillCreate,
    WorkspaceSkillList,
    WorkspaceSkillPatch,
} from "../types/workspace-skill";
import type {
    ExecutionSubmission,
    ExecutionSubmissionResponse,
    UIStateReport,
    ExecutionStateResponse,
    CancelResponse,
    MapSnapshotAccepted,
    MapSnapshotSubmission,
} from "../types/execution";
import {
    streamSSEGet,
    type SSEFrame,
    type StreamSSEOptions,
} from "../streaming/sse";

export class EntmootClient {
    constructor(
        /** HTTP client pointed at the Entmoot base path, e.g. /entmoot/api/v1 */
        private readonly http: ServiceClient,
    ) {}

    // -----------------------------------------------------------------------
    // Chat sessions (direct to Entmoot)
    // -----------------------------------------------------------------------

    async createChat(request: CreateChatRequest): Promise<ChatSession> {
        return this.http.post<ChatSession>("/chat", request);
    }

    /** List the authenticated user's chats (newest first). */
    async getChats(
        limit = 10,
        options: ListChatsOptions = {},
    ): Promise<ChatListResponse> {
        const params: Record<string, string | number | boolean> = { limit };
        if (options.status) params.status = options.status;
        if (options.offset) params.offset = options.offset;
        return this.http.get<ChatListResponse>("/chat", params);
    }

    async getChat(chatId: string): Promise<ChatSession> {
        if (!chatId) throw new Error("No chat ID provided");
        return this.http.get<ChatSession>(
            `/chat/${encodeURIComponent(chatId)}`,
        );
    }

    async updateChat(
        chatId: string,
        request: UpdateChatRequest,
    ): Promise<ChatSession> {
        return this.http.put<ChatSession>(
            `/chat/${encodeURIComponent(chatId)}`,
            request,
        );
    }

    /** Soft-delete a chat; the server answers 204 No Content. */
    async deleteChat(chatId: string): Promise<void> {
        await this.http.delete<void>(`/chat/${encodeURIComponent(chatId)}`);
    }

    // -----------------------------------------------------------------------
    // Chat streaming
    // -----------------------------------------------------------------------

    async resumeExecutionEvents(
        executionId: string,
        after?: number,
    ): Promise<StreamingEvent[]> {
        const id = encodeURIComponent(executionId);
        const qs = after != null ? `&after=${after}` : "";
        return this.http.get<StreamingEvent[]>(
            `/executions/${id}/events?format=json${qs}`,
        );
    }

    // -----------------------------------------------------------------------
    // Agents
    // -----------------------------------------------------------------------

    async listAgents(opts?: {
        include_system?: boolean;
        cursor?: string;
        limit?: number;
    }): Promise<PaginatedResponse<Agent>> {
        const params: Record<string, string | number | boolean> = {};
        if (opts?.include_system != null)
            params.include_system = opts.include_system;
        if (opts?.cursor) params.cursor = opts.cursor;
        if (opts?.limit != null) params.limit = opts.limit;
        return this.http.get<PaginatedResponse<Agent>>("/agents", params);
    }

    async getAgent(agentId: string): Promise<Agent> {
        return this.http.get<Agent>(
            `/agents/${encodeURIComponent(agentId)}`,
        );
    }

    async createAgent(request: AgentCreateRequest): Promise<Agent> {
        return this.http.post<Agent>("/agents", request);
    }

    async updateAgent(
        agentId: string,
        request: AgentUpdateRequest,
    ): Promise<Agent> {
        return this.http.put<Agent>(
            `/agents/${encodeURIComponent(agentId)}`,
            request,
        );
    }

    async deleteAgent(agentId: string): Promise<void> {
        await this.http.delete(
            `/agents/${encodeURIComponent(agentId)}`,
        );
    }

    // -----------------------------------------------------------------------
    // Execution history
    // -----------------------------------------------------------------------

    async listExecutions(
        opts?: ExecutionListOptions,
    ): Promise<PaginatedResponse<ExecutionRecord>> {
        const params: Record<string, string | number | boolean> = {};
        if (opts?.status) params.status = opts.status;
        if (opts?.start_time) params.start_time = opts.start_time;
        if (opts?.end_time) params.end_time = opts.end_time;
        if (opts?.cursor) params.cursor = opts.cursor;
        if (opts?.limit != null) params.limit = opts.limit;
        if (opts?.scriptId) params.script_id = opts.scriptId;
        return this.http.get<PaginatedResponse<ExecutionRecord>>(
            "/executions",
            params,
        );
    }

    async getExecution(executionId: string): Promise<ExecutionRecord> {
        return this.http.get<ExecutionRecord>(
            `/executions/${encodeURIComponent(executionId)}`,
        );
    }

    // -----------------------------------------------------------------------
    // Unified execution API
    // -----------------------------------------------------------------------

    async submitExecution(
        submission: ExecutionSubmission,
    ): Promise<ExecutionSubmissionResponse> {
        return this.http.post<ExecutionSubmissionResponse>(
            "/executions",
            submission,
        );
    }

    async *streamExecutionEvents(
        executionId: string,
        signal?: AbortSignal,
        after?: number,
        options?: StreamSSEOptions,
    ): AsyncGenerator<SSEFrame<StreamingEvent>, void, undefined> {
        const id = encodeURIComponent(executionId);
        const qs = after != null ? `?format=sse&after=${after}` : "";
        yield* streamSSEGet<StreamingEvent>(
            this.http,
            `/executions/${id}/events${qs}`,
            signal,
            options,
        );
    }

    async getExecutionStatus(
        executionId: string,
    ): Promise<ExecutionStateResponse> {
        return this.http.get<ExecutionStateResponse>(
            `/executions/${encodeURIComponent(executionId)}/status`,
        );
    }

    /**
     * Report what this browser's maps show after applying an execution's UI
     * actions, so the agent's `ui.state()` sees what was actually drawn.
     */
    async reportUiState(
        executionId: string,
        report: UIStateReport,
    ): Promise<void> {
        await this.http.put<void>(
            `/executions/${encodeURIComponent(executionId)}/ui-state`,
            report,
        );
    }

    async cancelExecution(
        executionId: string,
    ): Promise<CancelResponse> {
        return this.http.post<CancelResponse>(
            `/executions/${encodeURIComponent(executionId)}/cancel`,
        );
    }

    /**
     * Answer an agent's `ui.snapshot()` request with the captured map image
     * (or the reason there is none). The agent's turn is blocked waiting.
     */
    async submitMapSnapshot(
        executionId: string,
        requestId: string,
        reply: MapSnapshotSubmission,
    ): Promise<MapSnapshotAccepted> {
        return this.http.post<MapSnapshotAccepted>(
            `/executions/${encodeURIComponent(executionId)}/map-snapshots/${encodeURIComponent(requestId)}`,
            reply,
        );
    }

    /**
     * Stream a workspace's activity events.
     *
     * Pass `idleTimeoutMs` (longer than the server's 15s heartbeat) so a
     * silently stalled connection throws SSEIdleTimeoutError and the caller
     * can reconnect, instead of hanging forever.
     */
    async *streamWorkspaceEvents(
        workspaceId: string,
        signal?: AbortSignal,
        options?: { after?: number; types?: string } & StreamSSEOptions,
    ): AsyncGenerator<SSEFrame<StreamingEvent>, void, undefined> {
        const id = encodeURIComponent(workspaceId);
        const params = new URLSearchParams();
        if (options?.after != null) params.set("after", String(options.after));
        if (options?.types) params.set("types", options.types);
        const qs = params.toString() ? `?${params.toString()}` : "";
        yield* streamSSEGet<StreamingEvent>(
            this.http,
            `/workspace/${id}/events${qs}`,
            signal,
            { idleTimeoutMs: options?.idleTimeoutMs },
        );
    }

    // -----------------------------------------------------------------------
    // Scripts (agent-authored plans-as-code)
    //
    // Scripts live in entmoot: every reader of a script is an execution
    // component, and its run history is already here. Both reads AND writes are
    // plain REST — the write verbs used to be reached by invoking roots-aspen
    // MCP tools through the gateway, which meant the viewport depended on an
    // agent-facing tool surface to delete or schedule a script.
    // -----------------------------------------------------------------------

    /** List every script summary in the caller's workspace. */
    async listScripts(): Promise<ScriptSummary[]> {
        const scripts: ScriptSummary[] = [];
        const seenCursors = new Set<string>();
        let cursor: string | undefined;
        while (true) {
            const params: Record<string, string | number | boolean> = {
                limit: 100,
            };
            if (cursor) params.cursor = cursor;
            const response = await this.http.get<
                PaginatedResponse<ScriptSummary>
            >("/scripts", params);
            scripts.push(...(response.items ?? []));
            if (!response.has_more) return scripts;
            if (!response.next_cursor) {
                throw new Error(
                    "Entmoot pagination reported more scripts without a cursor",
                );
            }
            if (seenCursors.has(response.next_cursor)) {
                throw new Error("Entmoot pagination repeated a script cursor");
            }
            seenCursors.add(response.next_cursor);
            cursor = response.next_cursor;
        }
    }

    /** Fetch a single script by id (flat JSON). */
    async getScript(scriptId: string): Promise<Script> {
        return this.http.get<Script>(
            `/scripts/${encodeURIComponent(scriptId)}`,
        );
    }

    /**
     * Create or replace a script's content (name, code, description, params).
     *
     * Content-only upsert: schedule columns are owned by setScriptSchedule, so
     * saving new parameter defaults leaves a live cron intact. `sdk_scopes` are
     * re-derived server-side and never sent.
     */
    async saveScript(content: ScriptContent): Promise<Script> {
        return this.http.post<Script>("/scripts", content);
    }

    /**
     * Run a saved script now. Returns the execution id immediately — the run is
     * queued onto the job stream for the worker fleet, not executed inline.
     */
    async executeScript(
        scriptId: string,
        parameterOverrides?: Record<string, unknown>,
    ): Promise<ExecutionSubmissionResponse> {
        return this.http.post<ExecutionSubmissionResponse>("/executions", {
            params: {
                type: "script",
                script_id: scriptId,
                ...(parameterOverrides &&
                Object.keys(parameterOverrides).length > 0
                    ? { parameter_overrides: parameterOverrides }
                    : {}),
            },
        });
    }

    /**
     * Attach or change a script's cron schedule.
     *
     * The caller sends only the cron and timezone; a null cron turns the
     * schedule off. Scheduled runs derive authority from the owner's live
     * membership at run time — there is no server-side grant minted or revoked.
     */
    async setScriptSchedule(
        scriptId: string,
        cron: string | null,
        timezone?: string,
    ): Promise<Script> {
        return this.http.patch<Script>(
            `/scripts/${encodeURIComponent(scriptId)}/schedule`,
            {
                cron_schedule: cron,
                schedule_timezone:
                    timezone ??
                    Intl.DateTimeFormat().resolvedOptions().timeZone ??
                    "UTC",
            },
        );
    }

    /** Delete a script, with any schedule it carries. */
    async deleteScript(scriptId: string): Promise<void> {
        await this.http.delete(`/scripts/${encodeURIComponent(scriptId)}`);
    }

    // -----------------------------------------------------------------------
    // Alerts (monitors a script declares state for)
    //
    // A monitor lives beside the script that owns it. The UI only reads and
    // dismisses: writing state is the script's job (the alerts SDK namespace →
    // SetAlertState), never the UI's — so there is no create/update here, only
    // list / detail / feed / acknowledge / delete.
    // -----------------------------------------------------------------------

    /** List monitors in the caller's workspace, alarming first (the card grid). */
    async listAlerts(): Promise<AlertSummary[]> {
        const alerts: AlertSummary[] = [];
        const seenCursors = new Set<string>();
        let cursor: string | undefined;
        while (true) {
            const params: Record<string, string | number | boolean> = {
                limit: 100,
            };
            if (cursor) params.cursor = cursor;
            const response = await this.http.get<
                PaginatedResponse<AlertSummary>
            >("/alerts", params);
            alerts.push(...(response.items ?? []));
            if (!response.has_more) return alerts;
            if (!response.next_cursor) {
                throw new Error(
                    "Entmoot pagination reported more alerts without a cursor",
                );
            }
            if (seenCursors.has(response.next_cursor)) {
                throw new Error("Entmoot pagination repeated an alert cursor");
            }
            seenCursors.add(response.next_cursor);
            cursor = response.next_cursor;
        }
    }

    /**
     * The caller's undismissed alarming monitors — the notification feed.
     * Derived server-side (alarming AND not acknowledged since last change), so
     * the UI just renders it and does not compute unread state itself.
     */
    async getAlertFeed(): Promise<AlertSummary[]> {
        return this.http.get<AlertSummary[]>("/alerts/feed");
    }

    /** Fetch one monitor with its evidence — the card's "why?" view. */
    async getAlert(alertId: string): Promise<Alert> {
        return this.http.get<Alert>(
            `/alerts/${encodeURIComponent(alertId)}`,
        );
    }

    /** Dismiss a monitor from the caller's own feed (idempotent, per-user). */
    async acknowledgeAlert(alertId: string): Promise<void> {
        await this.http.post(
            `/alerts/${encodeURIComponent(alertId)}/acknowledge`,
        );
    }

    /** Delete a monitor (it reappears if its script still declares it). */
    async deleteAlert(alertId: string): Promise<void> {
        await this.http.delete(`/alerts/${encodeURIComponent(alertId)}`);
    }

    // -----------------------------------------------------------------------
    // Platform LLM administration (platform-admin gated server-side)
    //
    // One revisioned routing policy governs every tenant. Reads return the
    // stored revision; the PUT applies only at `expected_revision` and answers
    // 409 when another admin changed the policy first — the caller re-reads
    // rather than clobbering.
    // -----------------------------------------------------------------------

    /** The platform's current routing policy at its stored revision. */
    async getLlmSettings(): Promise<LLMSettings> {
        return this.http.get<LLMSettings>("/admin/llm/settings");
    }

    /**
     * Replace the routing policy under optimistic concurrency.
     *
     * `primary`/`fallbacks` are full replacements (an omitted primary clears
     * the chain, guarded by `confirm_clear`); `model_policy: null` retains
     * the current governance rules.
     */
    async updateLlmSettings(
        request: LLMSettingsUpdateRequest,
    ): Promise<LLMSettings> {
        return this.http.put<LLMSettings>("/admin/llm/settings", request);
    }

    /** The append-only policy audit history, newest-first. */
    async listLlmSettingsHistory(
        cursor?: string,
        limit = 50,
    ): Promise<PaginatedResponse<LLMSettingsHistoryEntry>> {
        const params: Record<string, string | number | boolean> = { limit };
        if (cursor) params.cursor = cursor;
        return this.http.get<PaginatedResponse<LLMSettingsHistoryEntry>>(
            "/admin/llm/settings/history",
            params,
        );
    }

    // -----------------------------------------------------------------------
    // Platform tool rate limits (platform-admin gated server-side)
    //
    // One revisioned document sets the per-user tool-call rate limits: global,
    // per server and per tool. Same concurrency contract as the LLM policy: the
    // PUT applies only at `expected_revision` and answers 409 otherwise.
    // -----------------------------------------------------------------------

    /** The current tool controls at their stored revision. */
    async getToolSettings(): Promise<ToolControlSettings> {
        return this.http.get<ToolControlSettings>("/admin/tools/settings");
    }

    /** Replace the tool controls under optimistic concurrency. */
    async updateToolSettings(
        request: ToolControlUpdateRequest,
    ): Promise<ToolControlSettings> {
        return this.http.put<ToolControlSettings>(
            "/admin/tools/settings",
            request,
        );
    }

    /**
     * The cached discovery snapshot — selectable-only by default, the full
     * catalog with `selectable=false`. An absent cache is an empty list; this
     * never triggers a refresh.
     */
    async listLlmModels(selectable = true): Promise<DiscoveredModel[]> {
        return this.http.get<DiscoveredModel[]>("/admin/llm/models", {
            selectable,
        });
    }

    /**
     * Start a background discovery refresh (202). The body is the status at
     * trigger time; completion is observed by polling `refreshed_at`
     * advancing, because the `running` flag is per-replica.
     */
    async triggerModelDiscovery(
        regionScope?: ModelDiscoveryRegionScope,
    ): Promise<ModelDiscoveryStatus> {
        return this.http.post<ModelDiscoveryStatus>(
            "/admin/llm/models/refresh",
            undefined,
            regionScope ? { region_scope: regionScope } : undefined,
        );
    }

    /** The in-flight refresh (this replica only) and last persisted snapshot. */
    async getModelDiscoveryStatus(): Promise<ModelDiscoveryStatus> {
        return this.http.get<ModelDiscoveryStatus>("/admin/llm/models/refresh");
    }

    /**
     * Probe one model's live tool-use support (runs inline — one provider
     * round-trip). On success the cached snapshot promotes the model to
     * selectable so it appears in the routing picker. A rejected tool-use
     * contract is a 200 with `success: false` and `tool_use_unsupported`, not
     * an error — the verdict is the result.
     */
    async testLlmModel(ref: ModelRef): Promise<ModelTestResult> {
        return this.http.post<ModelTestResult>("/admin/llm/models/test", ref);
    }

    // -----------------------------------------------------------------------
    // Workspace skills (the active workspace's own, beside the platform set)
    // -----------------------------------------------------------------------

    /**
     * The skills this workspace's agent may be offered: enabled platform skills
     * (instructions withheld) then the workspace's own, with whether the caller
     * may manage them.
     */
    async listWorkspaceSkills(): Promise<WorkspaceSkillList> {
        return this.http.get<WorkspaceSkillList>("/skills");
    }

    /** One workspace skill, else an enabled platform skill; 404 otherwise. */
    async getWorkspaceSkill(name: string): Promise<WorkspaceSkill> {
        return this.http.get<WorkspaceSkill>(
            `/skills/${encodeURIComponent(name)}`,
        );
    }

    /** Save a workspace skill; a name any skill already holds is a 409. */
    async createWorkspaceSkill(
        skill: WorkspaceSkillCreate,
    ): Promise<WorkspaceSkill> {
        return this.http.post<WorkspaceSkill>("/skills", skill);
    }

    /** Edit or enable/disable a workspace skill under optimistic concurrency. */
    async updateWorkspaceSkill(
        name: string,
        patch: WorkspaceSkillPatch,
    ): Promise<WorkspaceSkill> {
        return this.http.patch<WorkspaceSkill>(
            `/skills/${encodeURIComponent(name)}`,
            patch,
        );
    }

    /** Delete a workspace skill; a platform skill is a 404. */
    async deleteWorkspaceSkill(name: string): Promise<void> {
        await this.http.delete<void>(`/skills/${encodeURIComponent(name)}`);
    }

    // -----------------------------------------------------------------------
    // Platform agent context (skills, context blocks, system prompt)
    // -----------------------------------------------------------------------

    /** Every skill, enabled or not, ordered by name. */
    async listSkills(): Promise<Skill[]> {
        return this.http.get<Skill[]>("/admin/skills");
    }

    /** Create a custom skill; a name already taken is a 409. */
    async createSkill(skill: SkillCreate): Promise<Skill> {
        return this.http.post<Skill>("/admin/skills", skill);
    }

    /** Edit or enable/disable a skill under optimistic concurrency. */
    async updateSkill(name: string, patch: SkillPatch): Promise<Skill> {
        return this.http.patch<Skill>(
            `/admin/skills/${encodeURIComponent(name)}`,
            patch,
        );
    }

    /** Restore a built-in skill to its seeded version. */
    async resetSkill(name: string, reset: SkillReset): Promise<Skill> {
        return this.http.post<Skill>(
            `/admin/skills/${encodeURIComponent(name)}/reset`,
            reset,
        );
    }

    /** Delete a custom skill; a built-in is a 409 (disable it instead). */
    async deleteSkill(name: string): Promise<void> {
        await this.http.delete<void>(
            `/admin/skills/${encodeURIComponent(name)}`,
        );
    }

    /** Every context block, enabled or not, in prompt order. */
    async listContextBlocks(): Promise<ContextBlock[]> {
        return this.http.get<ContextBlock[]>("/admin/context-blocks");
    }

    /** Create a block; a 422 when enabled blocks would exceed the budget. */
    async createContextBlock(block: ContextBlockCreate): Promise<ContextBlock> {
        return this.http.post<ContextBlock>("/admin/context-blocks", block);
    }

    /** Edit, reorder, or enable/disable a block under optimistic concurrency. */
    async updateContextBlock(
        blockId: string,
        patch: ContextBlockPatch,
    ): Promise<ContextBlock> {
        return this.http.patch<ContextBlock>(
            `/admin/context-blocks/${encodeURIComponent(blockId)}`,
            patch,
        );
    }

    async deleteContextBlock(blockId: string): Promise<void> {
        await this.http.delete<void>(
            `/admin/context-blocks/${encodeURIComponent(blockId)}`,
        );
    }

    /** The chat agent's effective base prompt; revision 0 while shipped. */
    async getSystemPrompt(): Promise<SystemPrompt> {
        return this.http.get<SystemPrompt>("/admin/system-prompt");
    }

    /**
     * Override the base prompt template (`expected_revision: 0` creates the
     * override). A template that cannot render is a 422.
     */
    async updateSystemPrompt(update: SystemPromptUpdate): Promise<SystemPrompt> {
        return this.http.put<SystemPrompt>("/admin/system-prompt", update);
    }

    /** Remove the override, restoring the shipped prompt at revision 0. */
    async resetSystemPrompt(reset: SystemPromptReset): Promise<SystemPrompt> {
        return this.http.post<SystemPrompt>(
            "/admin/system-prompt/reset",
            reset,
        );
    }
}
