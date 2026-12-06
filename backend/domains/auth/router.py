"""Auth and Account HTTP router (/auth/*, /account/*)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Header, Request

from backend.adapters.email.resend import send_verification_email
from backend.adapters.storage.ops_config import load_ops_config, public_auth_config
from backend.contracts.account_settings import (
    AccountSummaryResponse,
    ChangePasswordRequest,
    ProfileUpdateRequest,
    UserPreferencesUpdateRequest,
    UserPreferencesView,
    UserPromptCommandCreateRequest,
    UserPromptCommandsResponse,
    UserPromptCommandUpdateRequest,
    UserPromptCommandView,
)
from backend.contracts.workbench import (
    AccountView,
    AuthConfigResponse,
    AuthCredentialsRequest,
    AuthSessionView,
    CaptchaChallengeResponse,
    CaptchaVerifyRequest,
    CaptchaVerifyResponse,
    ResetPasswordRequest,
    SendVerificationCodeRequest,
)
from backend.core.deps import (
    AuthFailureGuard,
    bearer_token,
    client_ip,
    current_account,
    require_state,
    require_user,
)
from backend.core.errors import AppError
from backend.domains.auth.captcha import GLOBAL_CAPTCHA

router = APIRouter(tags=["auth"])
_AUTH_GUARD = AuthFailureGuard()


def _auth_view(result) -> AuthSessionView:
    return AuthSessionView(
        account=AccountView(
            id=result.account.id,
            email=result.account.email,
            display_name=result.account.display_name,
            role=result.account.role,
        ),
        session={"token": result.token},
    )


@router.get("/auth/config", response_model=AuthConfigResponse)
async def auth_config(request: Request):
    db = getattr(request.app.state, "database", None)
    if db is None:
        return AuthConfigResponse()
    return AuthConfigResponse(**public_auth_config(db))


@router.post("/auth/captcha/challenge", response_model=CaptchaChallengeResponse)
async def auth_captcha_challenge(request: Request):
    ch = await asyncio.to_thread(GLOBAL_CAPTCHA.create_challenge, client_ip=client_ip(request))
    return CaptchaChallengeResponse(
        challenge_id=ch.challenge_id,
        bg_image=ch.bg_image,
        piece_image=ch.piece_image,
        y=ch.y,
        width=ch.width,
        height=ch.height,
        piece_width=ch.piece_width,
        piece_height=ch.piece_height,
    )


@router.post("/auth/captcha/verify", response_model=CaptchaVerifyResponse)
async def auth_captcha_verify(body: CaptchaVerifyRequest, request: Request):
    ok, token, err = GLOBAL_CAPTCHA.verify_challenge(
        challenge_id=body.challenge_id,
        x=body.x,
        duration_ms=body.duration_ms,
        trail=body.trail,
        client_ip=client_ip(request),
    )
    return CaptchaVerifyResponse(verified=ok, captcha_token=token, error=err)


@router.post("/auth/send-code")
async def send_auth_code(body: SendVerificationCodeRequest, request: Request):
    auth = require_state(request, "account_service")
    db = require_state(request, "database")
    cfg = load_ops_config(db)
    if not cfg.email_ready:
        raise AppError("email_provider_unconfigured", status_code=503)
    if body.purpose == "register" and not cfg.email_verification_enabled:
        raise AppError("email_verification_disabled", status_code=400)
    if body.purpose == "reset_password" and not cfg.allow_password_reset:
        raise AppError("password_reset_disabled", status_code=403)
    ip = client_ip(request)
    if cfg.captcha_enabled and not GLOBAL_CAPTCHA.validate_token(body.captcha_token or "", client_ip=ip):
        raise AppError("captcha_required", status_code=403)
    code_id, code = auth.issue_verification_code(email=body.email, purpose=body.purpose, request_ip=ip)
    res = await send_verification_email(
        api_key=cfg.resend_api_key,
        from_email=cfg.resend_from_email,
        from_name=cfg.resend_from_name,
        to_email=body.email.strip().lower(),
        purpose=body.purpose,
        code=code,
        expires_minutes=5,
    )
    if not res.ok:
        auth.cancel_verification_code(code_id)
        raise AppError(res.error_code or "email_send_failed", status_code=502, recoverable=True)
    return {"sent": True, "expires_in_seconds": 300, "cooldown_seconds": 60}


@router.post("/auth/reset-password", response_model=AuthSessionView)
async def reset_password(body: ResetPasswordRequest, request: Request):
    auth = require_state(request, "account_service")
    db = require_state(request, "database")
    cfg = load_ops_config(db)
    if not cfg.allow_password_reset or not cfg.email_ready:
        raise AppError("password_reset_disabled", status_code=403)
    guard_key = f"reset:{client_ip(request)}"
    _AUTH_GUARD.check(guard_key)
    try:
        result = _auth_view(
            auth.reset_password(email=body.email, verification_code=body.verification_code, new_password=body.new_password)
        )
        _AUTH_GUARD.reset(guard_key)
        return result
    except AppError:
        _AUTH_GUARD.record_failure(guard_key)
        raise


@router.post("/auth/register", response_model=AuthSessionView)
async def register(body: AuthCredentialsRequest, request: Request):
    auth = require_state(request, "account_service")
    db = require_state(request, "database")
    cfg = load_ops_config(db)
    require_code = cfg.email_verification_enabled and cfg.email_ready
    ip = client_ip(request)
    guard_key = f"register:{ip}"
    _AUTH_GUARD.check(guard_key)
    if not require_code and cfg.captcha_enabled and not GLOBAL_CAPTCHA.validate_token(body.captcha_token or "", client_ip=ip):
        raise AppError("captcha_required", status_code=403)
    try:
        result = _auth_view(
            auth.register(
                email=body.email,
                password=body.password,
                display_name=body.display_name,
                verification_code=body.verification_code,
                require_verification=require_code,
                register_ip=ip,
            )
        )
        _AUTH_GUARD.reset(guard_key)
        return result
    except AppError:
        _AUTH_GUARD.record_failure(guard_key)
        raise


@router.post("/auth/login", response_model=AuthSessionView)
async def login(body: AuthCredentialsRequest, request: Request):
    auth = require_state(request, "account_service")
    guard_key = f"login:{client_ip(request)}:{body.email.strip().lower()}"
    _AUTH_GUARD.check(guard_key)
    try:
        result = _auth_view(auth.login(email=body.email, password=body.password))
        _AUTH_GUARD.reset(guard_key)
        return result
    except AppError:
        _AUTH_GUARD.record_failure(guard_key)
        raise


@router.post("/auth/admin-login", response_model=AuthSessionView)
async def admin_login(body: AuthCredentialsRequest, request: Request):
    auth = require_state(request, "account_service")
    guard_key = f"admin:{client_ip(request)}:{body.email.strip().lower()}"
    _AUTH_GUARD.check(guard_key)
    try:
        result = _auth_view(auth.admin_login(email=body.email, password=body.password))
        _AUTH_GUARD.reset(guard_key)
        return result
    except AppError:
        _AUTH_GUARD.record_failure(guard_key)
        raise


@router.get("/auth/me", response_model=AccountView)
async def me(request: Request, authorization: str | None = Header(default=None)):
    principal = current_account(request, authorization)
    if principal is None:
        raise AppError("authentication_required", status_code=401)
    return AccountView(id=principal.id, email=principal.email, display_name=principal.display_name, role=principal.role)


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, authorization: str | None = Header(default=None)):
    auth = getattr(request.app.state, "account_service", None)
    if auth is None:
        return None
    auth.logout(bearer_token(authorization))
    return None


@router.patch("/account/profile", response_model=AccountView)
async def update_account_profile(body: ProfileUpdateRequest, request: Request, principal=Depends(require_user)):
    auth = require_state(request, "account_service")
    updated = auth.update_display_name(account_id=principal.id, display_name=body.display_name)
    return AccountView(id=updated.id, email=updated.email, display_name=updated.display_name, role=updated.role)


@router.post("/account/change-password")
async def change_account_password(
    body: ChangePasswordRequest,
    request: Request,
    authorization: str | None = Header(default=None),
    principal=Depends(require_user),
):
    auth = require_state(request, "account_service")
    auth.change_password(
        account_id=principal.id,
        current_password=body.current_password,
        new_password=body.new_password,
        keep_token=(authorization or "")[7:].strip() or None,
    )
    return {"status": "updated"}


@router.get("/account/preferences", response_model=UserPreferencesView)
async def get_account_preferences(request: Request, principal=Depends(require_user)):
    prefs = require_state(request, "account_preference_service")
    return UserPreferencesView(**prefs.get_preferences(principal.id))


@router.patch("/account/preferences", response_model=UserPreferencesView)
async def update_account_preferences(body: UserPreferencesUpdateRequest, request: Request, principal=Depends(require_user)):
    prefs = require_state(request, "account_preference_service")
    return UserPreferencesView(**prefs.update_preferences(principal.id, body.model_dump(exclude_unset=True)))


@router.get("/account/commands", response_model=UserPromptCommandsResponse)
async def list_account_commands(request: Request, principal=Depends(require_user)):
    prefs = require_state(request, "account_preference_service")
    return UserPromptCommandsResponse(commands=[UserPromptCommandView(**item) for item in prefs.list_commands(principal.id)])


@router.post("/account/commands", response_model=UserPromptCommandView)
async def create_account_command(body: UserPromptCommandCreateRequest, request: Request, principal=Depends(require_user)):
    prefs = require_state(request, "account_preference_service")
    return UserPromptCommandView(
        **prefs.create_command(
            account_id=principal.id,
            trigger=body.trigger,
            title=body.title,
            content=body.content,
            mode_hint=body.mode_hint,
        )
    )


@router.patch("/account/commands/{command_id}", response_model=UserPromptCommandView)
async def update_account_command(command_id: str, body: UserPromptCommandUpdateRequest, request: Request, principal=Depends(require_user)):
    prefs = require_state(request, "account_preference_service")
    return UserPromptCommandView(**prefs.update_command(account_id=principal.id, command_id=command_id, updates=body.model_dump(exclude_unset=True)))


@router.delete("/account/commands/{command_id}", status_code=204)
async def delete_account_command(command_id: str, request: Request, principal=Depends(require_user)):
    prefs = require_state(request, "account_preference_service")
    prefs.delete_command(account_id=principal.id, command_id=command_id)
    return None


@router.get("/account/summary", response_model=AccountSummaryResponse)
async def get_account_summary(request: Request, principal=Depends(require_user)):
    prefs = require_state(request, "account_preference_service")
    catalog_svc = getattr(request.app.state, "model_catalog_service", None)
    labels = catalog_svc.allowed_model_labels(principal.id, principal.role) if catalog_svc else []
    return AccountSummaryResponse(**prefs.account_summary(account_id=principal.id, allowed_model_labels=labels))
