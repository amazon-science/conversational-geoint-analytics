/**
 * Framework-agnostic HTTP client for Fangorn services.
 *
 * Unlike the app's client.ts this has:
 *  - No React / Next.js imports
 *  - No module-level singletons
 *  - No SSR guards (works in any JS runtime)
 *  - Pluggable auth via TokenProvider
 *  - Workspace set by the caller, not pulled from a Zustand store
 */

import type { TokenProvider } from "../auth/token-manager";

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------

export interface FangornConfig {
    /** Base URL for the gateway, e.g. "http://localhost:3000" */
    baseUrl: string;

    /** Token provider or a static token string. */
    auth: TokenProvider | { token: string };

    /** Default workspace ID (can be changed later via client.workspace). */
    defaultWorkspace?: string;

    /** API version prefix. Default: "v1". */
    apiVersion?: string;

    /** Called when a 401 is received. */
    onAuthExpired?: () => Promise<void> | void;
}

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

export class ApiError extends Error {
    constructor(
        message: string,
        public readonly status: number,
    ) {
        super(message);
        this.name = "ApiError";
    }
}

export class NotFoundError extends ApiError {
    constructor(message: string) {
        super(message, 404);
        this.name = "NotFoundError";
    }
}

// ---------------------------------------------------------------------------
// ServiceClient — the low-level HTTP adapter
// ---------------------------------------------------------------------------

export interface ServiceClient {
    get<T>(
        path: string,
        params?: Record<string, string | number | boolean>,
    ): Promise<T>;
    post<T>(
        path: string,
        data?: unknown,
        params?: Record<string, string | number | boolean>,
    ): Promise<T>;
    put<T>(
        path: string,
        data?: unknown,
        params?: Record<string, string | number | boolean>,
    ): Promise<T>;
    patch<T>(
        path: string,
        data?: unknown,
        params?: Record<string, string | number | boolean>,
    ): Promise<T>;
    delete<T>(
        path: string,
        params?: Record<string, string | number | boolean>,
    ): Promise<T>;
    /** Raw fetch with auth headers — for streaming and custom requests. */
    fetch(url: string, init?: RequestInit): Promise<Response>;
}

/**
 * Create a ServiceClient for a given base path (e.g. "/xylem/api/v1").
 *
 * All requests include:
 *  - Authorization header from the TokenProvider
 *  - X-Fangorn-Workspace header from the workspace getter
 *  - Standard error handling with 401 interception
 */
export function createServiceClient(
    basePath: string,
    getToken: () => Promise<string | null>,
    getWorkspace: () => string | null,
    onAuthExpired?: () => Promise<void> | void,
): ServiceClient {
    async function getHeaders(
        contentType = "application/json",
    ): Promise<Record<string, string>> {
        const headers: Record<string, string> = {
            "Content-Type": contentType,
        };

        const token = await getToken();
        if (token) {
            headers["Authorization"] = `Bearer ${token}`;
        }

        const ws = getWorkspace();
        if (ws) {
            headers["X-Fangorn-Workspace"] = ws;
        }

        return headers;
    }

    async function handleResponse<T>(response: Response): Promise<T> {
        if (!response.ok) {
            if (response.status === 401 && onAuthExpired) {
                await onAuthExpired();
            }

            const detail = await parseErrorDetail(response);
            throw new ApiError(detail, response.status);
        }

        if (response.status === 204) return undefined as T;
        return response.json();
    }

    async function request<T>(
        path: string,
        method: string,
        data?: unknown,
        params?: Record<string, string | number | boolean>,
    ): Promise<T> {
        let url = `${basePath}${path}`;

        if (params) {
            const searchParams = new URLSearchParams();
            for (const [key, value] of Object.entries(params)) {
                if (value !== undefined && value !== null && value !== "") {
                    searchParams.append(key, String(value));
                }
            }
            const qs = searchParams.toString();
            if (qs) url += `?${qs}`;
        }

        const headers = await getHeaders();
        const init: RequestInit = {
            method,
            headers,
            credentials: "include",
        };

        if (data) {
            init.body = JSON.stringify(data);
        }

        const response = await fetch(url, init);
        return handleResponse<T>(response);
    }

    async function rawFetch(
        url: string,
        init?: RequestInit,
    ): Promise<Response> {
        const defaults = await getHeaders();
        const merged = { ...defaults, ...(init?.headers as Record<string, string>) };

        // Strip empty-string values — allows callers to suppress defaults
        // (e.g. Content-Type for multipart uploads where the browser sets it).
        for (const key of Object.keys(merged)) {
            if (merged[key] === "") delete merged[key];
        }

        // Prepend basePath for relative URLs (paths starting with "/")
        const fullUrl = url.startsWith("/")
            ? `${basePath}${url}`
            : url;

        return fetch(fullUrl, {
            ...init,
            headers: merged,
            credentials: "include",
        });
    }

    return {
        get: <T>(
            path: string,
            params?: Record<string, string | number | boolean>,
        ) => request<T>(path, "GET", undefined, params),
        post: <T>(
            path: string,
            data?: unknown,
            params?: Record<string, string | number | boolean>,
        ) => request<T>(path, "POST", data, params),
        put: <T>(
            path: string,
            data?: unknown,
            params?: Record<string, string | number | boolean>,
        ) => request<T>(path, "PUT", data, params),
        patch: <T>(
            path: string,
            data?: unknown,
            params?: Record<string, string | number | boolean>,
        ) => request<T>(path, "PATCH", data, params),
        delete: <T>(
            path: string,
            params?: Record<string, string | number | boolean>,
        ) => request<T>(path, "DELETE", undefined, params),
        fetch: rawFetch,
    };
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

async function parseErrorDetail(response: Response): Promise<string> {
    try {
        const body = await response.json();
        if (body.detail) {
            return typeof body.detail === "string"
                ? body.detail
                : JSON.stringify(body.detail);
        }
    } catch {
        // response may not be JSON
    }
    return `API error: ${response.status} ${response.statusText}`;
}
