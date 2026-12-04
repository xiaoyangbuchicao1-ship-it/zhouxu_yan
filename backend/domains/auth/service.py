"""账户认证、令牌生命周期与初始管理员保障服务。"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.adapters.storage.audit import add_audit_event
from backend.adapters.storage.orm_models import AccountModel, EmailVerificationCodeModel, SessionModel
from backend.config.settings import AuthSettings, DatabaseSettings
from backend.core.db import Database
from backend.core.errors import AppError

EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
ACCOUNT_ROLES = frozenset({"user", "admin"})


@dataclass(frozen=True)
class AccountPrincipal:
    id: str
    email: str
    display_name: str
    role: str = "user"


@dataclass(frozen=True)
class AuthResult:
    account: AccountPrincipal
    token: str


class AccountService:
    def __init__(self, database: Database, database_settings: DatabaseSettings, auth_settings: AuthSettings):
        self.database = database
        self.database_settings = database_settings
        self.auth_settings = auth_settings
        self.passwords = PasswordHasher()

    def register(
        self,
        *,
        email: str,
        password: str,
        display_name: str = "",
        verification_code: str = "",
        require_verification: bool = False,
        register_ip: str | None = None,
    ) -> AuthResult:
        normalized_email = self._normalize_email(email)
        self._validate_password(password)
        normalized_name = display_name.strip()
        if len(normalized_name) > 80:
            raise AppError("display_name_too_long", status_code=400)
        now = self._now()
        with self.database.session() as session:
            existing = session.scalar(select(AccountModel.id).where(AccountModel.email == normalized_email).limit(1))
            if existing is not None:
                raise AppError("account_email_exists", status_code=409)
            if require_verification:
                self._consume_verification_code(session, email=normalized_email, purpose="register", code=verification_code, now=now)
            account = AccountModel(
                id=secrets.token_hex(16),
                email=normalized_email,
                display_name=normalized_name,
                password_hash=self.passwords.hash(password),
                status="active",
                role="user",
                register_ip=register_ip or None,
                created_at=now,
                updated_at=now,
            )
            session.add(account)
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                raise AppError("account_email_exists", status_code=409) from None
            result = self._create_session(session, account, now)
            add_audit_event(
                session,
                actor_id=account.id,
                target_account_id=account.id,
                action="auth.registered",
                resource_type="auth",
                resource_id=account.id,
                details={"email_verified": require_verification, "register_ip": register_ip or None},
            )
            session.commit()
            return result

    def issue_verification_code(self, *, email: str, purpose: str, request_ip: str = "") -> tuple[str, str]:
        if purpose not in {"register", "reset_password"}:
            raise AppError("verification_purpose_invalid", status_code=400)
        normalized_email = self._normalize_email(email)
        now = self._now()
        ip_key = (request_ip or "").strip()[:64]
        with self.database.session() as session:
            existing_account = session.scalar(select(AccountModel).where(AccountModel.email == normalized_email))
            if purpose == "register" and existing_account is not None:
                raise AppError("account_email_exists", status_code=409)
            if purpose == "reset_password":
                if existing_account is None:
                    raise AppError("email_not_registered", status_code=404)
                if existing_account.status != "active":
                    raise AppError("account_disabled", status_code=403)

            latest = session.scalar(
                select(EmailVerificationCodeModel)
                .where(EmailVerificationCodeModel.email == normalized_email, EmailVerificationCodeModel.purpose == purpose)
                .order_by(EmailVerificationCodeModel.created_at.desc())
                .limit(1)
            )
            if latest is not None and (now - self._as_utc(latest.created_at)).total_seconds() < 60:
                raise AppError("verification_cooldown", status_code=429, recoverable=True)

            day_count = session.scalar(
                select(func.count(EmailVerificationCodeModel.id)).where(
                    EmailVerificationCodeModel.email == normalized_email,
                    EmailVerificationCodeModel.created_at >= now - timedelta(hours=24),
                )
            ) or 0
            if day_count >= 10:
                raise AppError("verification_rate_limited", status_code=429, recoverable=True)
            if ip_key:
                ip_count = session.scalar(
                    select(func.count(EmailVerificationCodeModel.id)).where(
                        EmailVerificationCodeModel.request_ip == ip_key,
                        EmailVerificationCodeModel.created_at >= now - timedelta(hours=1),
                    )
                ) or 0
                if ip_count >= 25:
                    raise AppError("verification_rate_limited", status_code=429, recoverable=True)

            max_per_hour = max(1, int(os.environ.get("ZHOUXU_EMAIL_MAX_PER_HOUR", "60") or 60))
            max_per_day = max(1, int(os.environ.get("ZHOUXU_EMAIL_MAX_PER_DAY", "200") or 200))
            global_hour = session.scalar(
                select(func.count(EmailVerificationCodeModel.id)).where(EmailVerificationCodeModel.created_at >= now - timedelta(hours=1))
            ) or 0
            global_day = session.scalar(
                select(func.count(EmailVerificationCodeModel.id)).where(EmailVerificationCodeModel.created_at >= now - timedelta(hours=24))
            ) or 0
            if global_hour >= max_per_hour or global_day >= max_per_day:
                raise AppError("verification_rate_limited", status_code=429, recoverable=True)

            code = f"{secrets.randbelow(1_000_000):06d}"
            code_id = secrets.token_hex(16)
            session.add(
                EmailVerificationCodeModel(
                    id=code_id,
                    purpose=purpose,
                    email=normalized_email,
                    code_hash=self._hash_verification_code(normalized_email, purpose, code),
                    attempts=0,
                    request_ip=ip_key,
                    expires_at=now + timedelta(minutes=5),
                    consumed_at=None,
                    created_at=now,
                )
            )
            session.commit()
            return code_id, code

    def cancel_verification_code(self, code_id: str) -> None:
        with self.database.session() as session:
            row = session.get(EmailVerificationCodeModel, code_id)
            if row is not None and row.consumed_at is None:
                session.delete(row)
                session.commit()

    def reset_password(self, *, email: str, verification_code: str, new_password: str) -> AuthResult:
        normalized_email = self._normalize_email(email)
        self._validate_password(new_password)
        now = self._now()
        with self.database.session() as session:
            account = session.scalar(select(AccountModel).where(AccountModel.email == normalized_email))
            if account is None:
                raise AppError("email_not_registered", status_code=404)
            if account.status != "active":
                raise AppError("account_disabled", status_code=403)
            self._consume_verification_code(session, email=normalized_email, purpose="reset_password", code=verification_code, now=now)
            account.password_hash = self.passwords.hash(new_password)
            account.updated_at = now
            self.revoke_sessions(session, account.id, now)
            result = self._create_session(session, account, now)
            add_audit_event(session, actor_id=account.id, target_account_id=account.id, action="auth.password_reset", resource_type="auth", resource_id=account.id)
            session.commit()
            return result

    def _consume_verification_code(self, session, *, email: str, purpose: str, code: str, now: datetime) -> None:
        clean_code = (code or "").strip()
        if not clean_code or len(clean_code) != 6 or not clean_code.isdigit():
            raise AppError("verification_code_invalid", status_code=400)
        row = session.scalar(
            select(EmailVerificationCodeModel)
            .where(
                EmailVerificationCodeModel.email == email,
                EmailVerificationCodeModel.purpose == purpose,
                EmailVerificationCodeModel.consumed_at.is_(None),
            )
            .order_by(EmailVerificationCodeModel.created_at.desc())
            .limit(1)
        )
        if row is None or self._as_utc(row.expires_at) <= now:
            raise AppError("verification_code_expired", status_code=400)
        if row.attempts >= 5:
            raise AppError("verification_code_exhausted", status_code=400)
        if not secrets.compare_digest(row.code_hash, self._hash_verification_code(email, purpose, clean_code)):
            row.attempts += 1
            session.commit()
            raise AppError("verification_code_invalid", status_code=400)
        row.consumed_at = now

    @staticmethod
    def _hash_verification_code(email: str, purpose: str, code: str) -> str:
        return hashlib.sha256(f"{email}:{purpose}:{code}".encode("utf-8")).hexdigest()

    def login(self, *, email: str, password: str, required_role: str | None = None) -> AuthResult:
        if required_role is not None and required_role not in ACCOUNT_ROLES:
            raise ValueError("unsupported_account_role")
        normalized_email = self._normalize_email(email)
        with self.database.session() as session:
            account = session.scalar(select(AccountModel).where(AccountModel.email == normalized_email))
            if account is None:
                raise AppError("authentication_failed", status_code=401)
            try:
                valid = self.passwords.verify(account.password_hash, password)
            except (InvalidHashError, VerificationError, VerifyMismatchError):
                valid = False
            if not valid:
                self._audit_failure(session, account.id, "wrong_password", required_role)
                raise AppError("authentication_failed", status_code=401)
            if account.status != "active":
                self._audit_failure(session, account.id, "account_disabled", required_role)
                raise AppError("account_disabled", status_code=403)
            if required_role is not None and account.role != required_role:
                self._audit_failure(session, account.id, "not_an_administrator", required_role)
                raise AppError("admin_required", status_code=401)
            result = self._create_session(session, account, self._now())
            add_audit_event(session, actor_id=account.id, target_account_id=account.id, action="auth.login", resource_type="auth", resource_id=account.id)
            session.commit()
            return result

    def admin_login(self, *, email: str, password: str) -> AuthResult:
        return self.login(email=email, password=password, required_role="admin")

    def ensure_admin(self, *, email: str, password: str, display_name: str = "管理员") -> AccountPrincipal:
        """Create the deployment bootstrap admin once; preserve existing credentials on restart."""
        normalized_email = self._normalize_email(email)
        self._validate_password(password)
        normalized_name = display_name.strip()
        if len(normalized_name) > 80:
            raise AppError("display_name_too_long", status_code=400)
        with self.database.session() as session:
            account = session.scalar(select(AccountModel).where(AccountModel.email == normalized_email))
            if account is not None:
                if account.role != "admin":
                    raise AppError("admin_email_conflict", status_code=409)
                if account.status != "active":
                    raise AppError("admin_account_inactive", status_code=403)
                return self._principal(account)
            now = self._now()
            account = AccountModel(
                id=secrets.token_hex(16),
                email=normalized_email,
                display_name=normalized_name,
                password_hash=self.passwords.hash(password),
                status="active",
                role="admin",
                created_at=now,
                updated_at=now,
            )
            session.add(account)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                raise AppError("admin_email_conflict", status_code=409) from None
            return self._principal(account)

    def has_active_admin(self) -> bool:
        with self.database.session() as session:
            return session.scalar(select(AccountModel.id).where(AccountModel.role == "admin", AccountModel.status == "active").limit(1)) is not None

    def authenticate(self, token: str, *, update_last_seen: bool = True) -> AccountPrincipal:
        if not token or len(token) > 256:
            raise AppError("authentication_required", status_code=401)
        token_hash = self._hash_token(token)
        with self.database.session() as session:
            auth_session = session.scalar(select(SessionModel).where(SessionModel.token_hash == token_hash))
            now = self._now()
            if (
                auth_session is None
                or auth_session.revoked_at is not None
                or self._as_utc(auth_session.expires_at) <= now
                or auth_session.account is None
                or auth_session.account.status != "active"
            ):
                raise AppError("authentication_required", status_code=401)
            if update_last_seen:
                auth_session.last_seen_at = now
                session.commit()
            return self._principal(auth_session.account)

    def update_display_name(self, *, account_id: str, display_name: str) -> AccountPrincipal:
        normalized_name = display_name.strip()
        if len(normalized_name) > 80:
            raise AppError("display_name_too_long", status_code=422)
        with self.database.session() as session:
            account = session.get(AccountModel, account_id)
            if account is None or account.status != "active":
                raise AppError("authentication_required", status_code=401)
            account.display_name = normalized_name
            account.updated_at = self._now()
            session.commit()
            return self._principal(account)

    def change_password(self, *, account_id: str, current_password: str, new_password: str, keep_token: str | None = None) -> None:
        self._validate_password(new_password)
        with self.database.session() as session:
            account = session.get(AccountModel, account_id)
            if account is None or account.status != "active":
                raise AppError("authentication_required", status_code=401)
            try:
                valid = self.passwords.verify(account.password_hash, current_password)
            except (InvalidHashError, VerificationError, VerifyMismatchError):
                valid = False
            if not valid:
                raise AppError("authentication_failed", status_code=401)
            now = self._now()
            account.password_hash = self.passwords.hash(new_password)
            account.updated_at = now
            self.revoke_sessions(session, account.id, now, except_token=keep_token)
            add_audit_event(session, actor_id=account.id, target_account_id=account.id, action="auth.password_changed", resource_type="auth", resource_id=account.id)
            session.commit()

    def logout(self, token: str) -> None:
        if not token:
            raise AppError("authentication_required", status_code=401)
        with self.database.session() as session:
            auth_session = session.scalar(select(SessionModel).where(SessionModel.token_hash == self._hash_token(token)))
            if auth_session is None or auth_session.revoked_at is not None:
                raise AppError("authentication_required", status_code=401)
            auth_session.revoked_at = self._now()
            session.commit()

    def revoke_sessions(self, session, account_id: str, now: datetime, *, except_token: str | None = None) -> None:
        keep = self._hash_token(except_token) if except_token else None
        for row in session.scalars(select(SessionModel).where(SessionModel.account_id == account_id, SessionModel.revoked_at.is_(None))):
            if row.token_hash != keep:
                row.revoked_at = now

    def _audit_failure(self, session, account_id: str, reason: str, required_role: str | None) -> None:
        add_audit_event(
            session,
            actor_id=account_id,
            target_account_id=account_id,
            action="auth.login_failed",
            resource_type="auth",
            resource_id=account_id,
            outcome="failed",
            details={"reason": reason, "entry": "admin" if required_role == "admin" else "user"},
        )
        session.commit()

    def _create_session(self, session, account: AccountModel, now: datetime) -> AuthResult:
        token = secrets.token_urlsafe(self.auth_settings.token_bytes)
        session.add(
            SessionModel(
                id=secrets.token_hex(16),
                account_id=account.id,
                token_hash=self._hash_token(token),
                created_at=now,
                last_seen_at=now,
                expires_at=now + timedelta(seconds=self.database_settings.session_ttl_seconds),
            )
        )
        return AuthResult(account=self._principal(account), token=token)

    def _normalize_email(self, email: str) -> str:
        normalized = email.strip().lower()
        if len(normalized) > 320 or not EMAIL_PATTERN.fullmatch(normalized):
            raise AppError("email_invalid", status_code=400)
        return normalized

    def _validate_password(self, password: str) -> None:
        if len(password) < self.auth_settings.password_min_length:
            raise AppError("password_length_invalid", status_code=400)

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _principal(account: AccountModel) -> AccountPrincipal:
        return AccountPrincipal(id=account.id, email=account.email, display_name=account.display_name, role=account.role)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
