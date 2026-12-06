"""FastAPI 请求依赖、访问者 IP 解析、限流防爆与统一鉴权守卫。"""

from __future__ import annotations

import ipaddress
import os
from time import monotonic

from fastapi import Header, Request

from backend.core.errors import AppError

_TRUSTED_PROXY_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
)


def _is_trusted_proxy_peer(host: str) -> bool:
    if not host or host in {"testclient", "localhost"}:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(addr in net for net in _TRUSTED_PROXY_NETWORKS)


def _valid_ip_header(raw: str) -> str:
    candidate = raw.strip()
    if not candidate:
        return ""
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return ""
    return candidate[:64]


def client_ip(request: Request) -> str:
    """Resolve visitor IP across Cloudflare Tunnel, Nginx, and direct peers."""
    peer = (request.client.host if request.client else "").strip()
    if _is_trusted_proxy_peer(peer) and os.environ.get("ZHOUXU_TRUST_PROXY_HEADERS", "0").strip() == "1":
        # CF-Connecting-IP is only trustworthy when the deployment explicitly
        # says a Cloudflare edge has stripped and re-injected it.  A direct
        # request to the API may otherwise forge this header to evade throttles.
        if os.environ.get("ZHOUXU_TRUST_CLOUDFLARE", "0").strip() == "1":
            cf_ip = _valid_ip_header(request.headers.get("cf-connecting-ip", ""))
            if cf_ip:
                return cf_ip
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip[:64]
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            parts = [p.strip() for p in forwarded.split(",") if p.strip()]
            if parts:
                return parts[-1][:64]
    return peer[:64]


class AuthFailureGuard:
    """Sliding-window brute-force throttle for login, register, and reset routes."""

    def __init__(self, *, max_failures: int = 12, window_seconds: int = 600):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, list[float]] = {}

    def _prune(self, key: str, now: float) -> list[float]:
        cutoff = now - self.window_seconds
        recent = [ts for ts in self._failures.get(key, ()) if ts >= cutoff]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return recent

    def check(self, key: str) -> None:
        if key and len(self._prune(key, monotonic())) >= self.max_failures:
            raise AppError("auth_rate_limited", status_code=429, recoverable=True)

    def record_failure(self, key: str) -> None:
        if not key:
            return
        now = monotonic()
        recent = self._prune(key, now)
        recent.append(now)
        self._failures[key] = recent
        if len(self._failures) > 4096:
            oldest = next(iter(self._failures))
            self._failures.pop(oldest, None)

    def reset(self, key: str) -> None:
        if key:
            self._failures.pop(key, None)


def bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise AppError("authentication_required", status_code=401)
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AppError("authentication_required", status_code=401)
    return token.strip()


def current_account(request: Request, authorization: str | None = None):
    auth = getattr(request.app.state, "account_service", None)
    if auth is None or not authorization:
        return None
    token = bearer_token(authorization)
    return auth.authenticate(token)


def require_user(
    request: Request,
    authorization: str | None = Header(default=None),
):
    auth = getattr(request.app.state, "account_service", None)
    if auth is None:
        raise AppError("service_unavailable", status_code=503)
    token = bearer_token(authorization)
    return auth.authenticate(token)


def require_admin(
    request: Request,
    authorization: str | None = Header(default=None),
):
    principal = require_user(request, authorization)
    if principal.role != "admin":
        raise AppError("admin_required", status_code=403)
    return principal


def require_state(request: Request, attr: str):
    value = getattr(request.app.state, attr, None)
    if value is None:
        raise AppError("service_unavailable", status_code=503)
    return value
