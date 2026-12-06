import { resolveErrorMessage } from "./error-messages.ts";
import { saveSession } from "../auth/auth-session.ts";

export function handleUnauthorized(status: number): void {
  if (status === 401) saveSession(null, resolveErrorMessage("authentication_required", undefined, status));
}

export interface ErrorEnvelopePayload {
  detail?: unknown;
  error?: {
    code?: string;
    message?: string;
    recoverable?: boolean;
  };
}

export class ApiError extends Error {
  constructor(
    public code: string,
    public status = 0,
    message?: string,
    public recoverable = false,
  ) {
    super(message || resolveErrorMessage(code, undefined, status));
    this.name = "ApiError";
  }
}

export function resolveApiBase(): string {
  const runtimeEnv: Record<string, string | undefined> =
    (import.meta as ImportMeta & { env?: Record<string, string> }).env ?? {};
  return (runtimeEnv.VITE_API_BASE_URL || "/api").replace(/\/$/, "");
}

export function parseApiErrorPayload(status: number, data: unknown): { code: string; message: string; recoverable: boolean } {
  const body = (data && typeof data === "object" ? data : {}) as ErrorEnvelopePayload;
  const errCode = typeof body.error?.code === "string"
    ? body.error.code
    : (typeof body.detail === "string" ? body.detail : (status >= 500 ? "unavailable" : "request_failed"));
  const serverMsg = typeof body.error?.message === "string" ? body.error.message : undefined;
  const msg = resolveErrorMessage(errCode, serverMsg, status);
  return {
    code: errCode,
    message: msg,
    recoverable: Boolean(body.error?.recoverable),
  };
}

export interface ApiFetchOptions extends RequestInit {
  token?: string | null;
  timeoutMs?: number;
  lifetimeSignal?: AbortSignal;
}

export async function apiFetchJson<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
  const { token, timeoutMs, lifetimeSignal, signal, headers: rawHeaders, ...rest } = options;
  const controller = new AbortController();
  const externalSignals = [lifetimeSignal, signal].filter(Boolean) as AbortSignal[];
  const abort = () => controller.abort();
  let timedOut = false;
  for (const s of externalSignals) {
    if (s.aborted) controller.abort();
    else s.addEventListener("abort", abort, { once: true });
  }
  const effectiveTimeout = timeoutMs ?? (rest.body instanceof FormData ? 180000 : 30000);
  const timer = typeof window !== "undefined"
    ? window.setTimeout(() => { timedOut = true; controller.abort(); }, effectiveTimeout)
    : undefined;

  try {
    const headers = new Headers(rawHeaders);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (typeof rest.body === "string" && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    const response = await fetch(`${resolveApiBase()}${path}`, {
      ...rest,
      headers,
      signal: controller.signal,
      credentials: "omit",
      cache: "no-store",
    });
    if (response.status === 204) return undefined as T;
    const data = await response.json().catch(() => undefined);
    if (!response.ok) {
      if (token) handleUnauthorized(response.status);
      const parsed = parseApiErrorPayload(response.status, data);
      throw new ApiError(parsed.code, response.status, parsed.message, parsed.recoverable);
    }
    return data as T;
  } catch (err) {
    if (externalSignals.some((s) => s.aborted)) throw err;
    if (err instanceof ApiError) throw err;
    throw new ApiError(timedOut ? "timeout" : "network");
  } finally {
    if (timer !== undefined && typeof window !== "undefined") window.clearTimeout(timer);
    for (const s of externalSignals) s.removeEventListener("abort", abort);
  }
}
