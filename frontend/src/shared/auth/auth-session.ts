import { useSyncExternalStore } from "react";

export interface AuthSession {
  account: { id: string; email: string; display_name: string; role: "user" | "admin" };
  session: { token: string };
}

export type AccountRole = AuthSession["account"]["role"];
export type AccountView = AuthSession["account"];
export type AuthAccount = AccountView;

export function isAuthSession(value: unknown): value is AuthSession {
  if (!value || typeof value !== "object") return false;
  const candidate = value as AuthSession;
  return typeof candidate.account?.id === "string" && Boolean(candidate.account.id)
    && typeof candidate.account?.email === "string"
    && typeof candidate.account?.display_name === "string"
    && (candidate.account?.role === "user" || candidate.account?.role === "admin")
    && typeof candidate.session?.token === "string" && Boolean(candidate.session.token);
}

const STORAGE_KEY = "zhouxu.auth.session.v1";

function readSession(): AuthSession | null {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || "null");
    return isAuthSession(value) ? value : null;
  } catch {
    return null;
  }
}

let currentSession = readSession();
let signedOutNotice: string | null = null;
const listeners = new Set<() => void>();

export function getSignedOutNotice() {
  return signedOutNotice;
}

export function saveSession(session: AuthSession | null, notice?: string) {
  try {
    if (session) sessionStorage.setItem(STORAGE_KEY, JSON.stringify(session));
    else sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Browser storage may be restricted; keep the in-memory session usable.
  }
  currentSession = session;
  signedOutNotice = session ? null : notice || null;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useAuthSession() {
  return useSyncExternalStore(subscribe, () => currentSession, () => null);
}
