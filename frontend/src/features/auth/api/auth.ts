import { ApiError, apiFetchJson, resolveApiBase } from "../../../shared/api/client.ts";
import { resolveErrorMessage } from "../../../shared/api/error-messages.ts";
import {
  isAuthSession,
  type AccountRole,
  type AuthAccount,
  type AuthSession,
} from "../../../shared/auth/auth-session.ts";

export type { AccountRole, AuthAccount, AuthSession };
export { isAuthSession };

export type AuthMode = "login" | "register";

export interface AuthCredentials {
  email: string;
  password: string;
  display_name?: string;
  verification_code?: string;
}

export type VerificationPurpose = "register" | "reset_password";

export interface AuthConfig {
  email_verification_enabled: boolean;
  allow_password_reset: boolean;
  captcha_enabled?: boolean;
}

export interface CaptchaChallenge {
  challenge_id: string;
  bg_image: string;
  piece_image: string;
  y: number;
  width: number;
  height: number;
  piece_width: number;
  piece_height: number;
}

export interface CaptchaVerifyResult {
  verified: boolean;
  captcha_token?: string | null;
  error?: string | null;
}

export interface SendCodeResult {
  sent: boolean;
  expires_in_seconds: number;
  cooldown_seconds: number;
}

export interface ResetPasswordPayload {
  email: string;
  verification_code: string;
  new_password: string;
}

export class AuthApiError extends ApiError {
  constructor(code: string, status = 0, message?: string) {
    super(code, status, message || authErrorMessage(code));
    this.name = "AuthApiError";
  }
}

export function authErrorMessage(code: string): string {
  return resolveErrorMessage(code);
}

export function resolveAuthApiBase(): string {
  return resolveApiBase();
}

export function validateCredentials(mode: AuthMode, values: AuthCredentials) {
  const errors: Partial<Record<keyof AuthCredentials, string>> = {};
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(values.email.trim())) {
    errors.email = "请填写有效的邮箱地址。";
  }
  if (!values.password) {
    errors.password = "请输入密码。";
  } else if (mode === "register" && [...values.password].length < 12) {
    errors.password = "密码需要至少 12 个字符。";
  }
  return errors;
}

async function authRequest(path: string, options: RequestInit = {}, signal?: AbortSignal): Promise<unknown> {
  try {
    const data = await apiFetchJson<unknown>(path, {
      ...options,
      signal,
      timeoutMs: 15000,
      headers: { "Content-Type": "application/json", ...options.headers },
    });
    if (options.method === "POST" && path === "/auth/logout") return data;
    if (data === undefined || data === null) throw new AuthApiError("invalid_response");
    return data;
  } catch (err) {
    if (err instanceof AuthApiError) throw err;
    if (err instanceof ApiError) throw new AuthApiError(err.code, err.status, err.message);
    throw err;
  }
}

export async function fetchAuthConfig(signal?: AbortSignal): Promise<AuthConfig> {
  const data = await authRequest("/auth/config", {}, signal);
  if (!data || typeof data !== "object") throw new AuthApiError("invalid_response");
  const candidate = data as Record<string, unknown>;
  return {
    email_verification_enabled: Boolean(candidate.email_verification_enabled),
    allow_password_reset: Boolean(candidate.allow_password_reset),
    captcha_enabled: candidate.captcha_enabled !== undefined ? Boolean(candidate.captcha_enabled) : true,
  };
}

export async function requestCaptchaChallenge(signal?: AbortSignal): Promise<CaptchaChallenge> {
  const data = await authRequest("/auth/captcha/challenge", { method: "POST" }, signal);
  if (!data || typeof data !== "object") throw new AuthApiError("invalid_response");
  return data as CaptchaChallenge;
}

export async function verifyCaptcha(
  payload: { challenge_id: string; x: number; duration_ms: number; trail?: number[][] },
  signal?: AbortSignal,
): Promise<CaptchaVerifyResult> {
  const data = await authRequest("/auth/captcha/verify", { method: "POST", body: JSON.stringify(payload) }, signal);
  if (!data || typeof data !== "object") throw new AuthApiError("invalid_response");
  return data as CaptchaVerifyResult;
}

export async function sendVerificationCode(
  email: string,
  purpose: VerificationPurpose,
  captcha_token?: string,
  signal?: AbortSignal,
): Promise<SendCodeResult> {
  const data = await authRequest(
    "/auth/send-code",
    {
      method: "POST",
      body: JSON.stringify({ email: email.trim().toLowerCase(), purpose, captcha_token }),
    },
    signal,
  );
  if (!data || typeof data !== "object") throw new AuthApiError("invalid_response");
  const candidate = data as Record<string, unknown>;
  return {
    sent: Boolean(candidate.sent),
    expires_in_seconds: Number(candidate.expires_in_seconds ?? 300),
    cooldown_seconds: Number(candidate.cooldown_seconds ?? 60),
  };
}

export async function resetPassword(values: ResetPasswordPayload, signal?: AbortSignal) {
  const payload = {
    email: values.email.trim().toLowerCase(),
    verification_code: values.verification_code.trim(),
    new_password: values.new_password,
  };
  const data = await authRequest("/auth/reset-password", { method: "POST", body: JSON.stringify(payload) }, signal);
  if (!isAuthSession(data)) throw new AuthApiError("invalid_response");
  return data;
}

export async function authenticate(
  mode: AuthMode,
  values: AuthCredentials,
  signal?: AbortSignal,
  captcha_token?: string,
) {
  const payload: AuthCredentials & { captcha_token?: string } = {
    email: values.email.trim().toLowerCase(),
    password: values.password,
  };
  if (mode === "register") {
    payload.display_name = values.display_name?.trim() || "";
    if (values.verification_code?.trim()) {
      payload.verification_code = values.verification_code.trim();
    }
    if (captcha_token) {
      payload.captcha_token = captcha_token;
    }
  }
  const data = await authRequest(`/auth/${mode}`, { method: "POST", body: JSON.stringify(payload) }, signal);
  if (!isAuthSession(data)) throw new AuthApiError("invalid_response");
  return data;
}

export async function authenticateAdmin(values: AuthCredentials, signal?: AbortSignal) {
  const payload: AuthCredentials = { email: values.email.trim().toLowerCase(), password: values.password };
  const data = await authRequest("/auth/admin-login", { method: "POST", body: JSON.stringify(payload) }, signal);
  if (!isAuthSession(data) || data.account.role !== "admin") throw new AuthApiError("invalid_response");
  return data;
}

export async function verifySession(token: string, signal?: AbortSignal) {
  const data = await authRequest("/auth/me", { headers: { Authorization: `Bearer ${token}` } }, signal);
  if (!data || typeof data !== "object" || typeof (data as { id?: unknown }).id !== "string"
    || ((data as { role?: unknown }).role !== "user" && (data as { role?: unknown }).role !== "admin")) {
    throw new AuthApiError("invalid_response");
  }
  return data;
}

export async function revokeSession(token: string, signal?: AbortSignal) {
  await authRequest("/auth/logout", { method: "POST", headers: { Authorization: `Bearer ${token}` } }, signal);
}
