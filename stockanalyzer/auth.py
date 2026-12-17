"""Database-backed Argon2 authentication and lockout service."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from sqlalchemy import delete, select

from stockanalyzer.db.models import BrowserSession, User
from stockanalyzer.db.session import session_scope

_GENERIC = "Invalid username or password"


class AuthError(RuntimeError):
    pass


def dev_login_username(app_env: str, database_url: str, requested: str | None) -> str | None:
    """The account to sign in without a password, for local development only.

    All three must hold: ``APP_ENV=development``, a SQLite database, and
    ``DEV_AUTO_LOGIN`` naming the account. Anything else returns ``None``, so a
    production or PostgreSQL deployment can never skip the password.
    """
    username = (requested or "").strip().lower()
    if not username or app_env != "development" or not database_url.startswith("sqlite"):
        return None
    return username


class AuthService:
    def __init__(self, max_failures: int = 5, lockout_minutes: int = 15):
        self.max_failures = max_failures
        self.lockout_minutes = lockout_minutes
        self.hasher = PasswordHasher()

    def create_user(self, username: str, password: str, *, is_admin: bool = False) -> User:
        username = username.strip().lower()
        if not username or len(password) < 12:
            raise ValueError("Username is required and password must be at least 12 characters")
        with session_scope() as session:
            if session.scalar(select(User).where(User.username == username)):
                raise ValueError("Username already exists")
            user = User(username=username, password_hash=self.hasher.hash(password), is_admin=is_admin)
            session.add(user)
            session.flush()
            return user

    def session_user(self, user_id: str, session_revision: int | None = None) -> User | None:
        """Return an active user, optionally checking a revision for non-browser callers."""
        with session_scope() as session:
            user = session.get(User, user_id)
            if user is None or not user.is_active:
                return None
            if session_revision is not None and user.session_revision != session_revision:
                return None
            return user

    def active_user(self, username: str) -> User | None:
        """An active account by username, for the local development sign-in."""
        with session_scope() as session:
            user = session.scalar(select(User).where(User.username == username.strip().lower()))
            return user if user is not None and user.is_active else None

    def browser_session_user(self, user_id: str, session_revision: object) -> User | None:
        """Validate a browser session fail-closed against its integer revision."""
        if type(session_revision) is not int:
            return None
        return self.session_user(user_id, session_revision)

    # --- remembered sign-in (the browser cookie) --------------------------- #
    # The cookie carries a random token; the database keeps its SHA-256 only, so
    # a database leak does not hand out working sessions. A session dies on its
    # expiry, on log out, and whenever the account's session_revision moves
    # (password change or admin reset), or the account is disabled.
    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def start_browser_session(self, user_id: str, session_revision: int, hours: int) -> str:
        """Remember this browser for ``hours``; returns the token for its cookie."""
        token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        with session_scope() as session:
            session.execute(delete(BrowserSession).where(BrowserSession.expires_at < now))
            session.add(BrowserSession(
                user_id=user_id, token_hash=self._token_hash(token),
                session_revision=session_revision, created_at=now,
                expires_at=now + timedelta(hours=hours)))
        return token

    def resume_browser_session(self, token: str | None) -> User | None:
        """The active user a cookie token belongs to, or None (fail closed)."""
        if not token or not isinstance(token, str) or len(token) > 128:
            return None
        now = datetime.now(timezone.utc)
        with session_scope() as session:
            row = session.scalar(select(BrowserSession).where(
                BrowserSession.token_hash == self._token_hash(token)))
            if row is None:
                return None
            expires = row.expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            user = session.get(User, row.user_id)
            if (expires <= now or user is None or not user.is_active
                    or user.session_revision != row.session_revision):
                session.delete(row)
                return None
            return user

    def end_browser_session(self, token: str | None) -> None:
        """Forget this browser (log out). Unknown tokens are ignored."""
        if not token or not isinstance(token, str):
            return
        with session_scope() as session:
            session.execute(delete(BrowserSession).where(
                BrowserSession.token_hash == self._token_hash(token)))

    def change_password(self, user_id: str, current_password: str, new_password: str) -> User:
        if len(new_password) < 12:
            raise ValueError("Password must be at least 12 characters")
        with session_scope() as session:
            user = session.get(User, user_id, with_for_update=True)
            if user is None or not user.is_active:
                raise AuthError(_GENERIC)
            try:
                valid = self.hasher.verify(user.password_hash, current_password)
            except (VerifyMismatchError, InvalidHashError):
                valid = False
            if not valid:
                raise AuthError(_GENERIC)
            user.password_hash = self.hasher.hash(new_password)
            user.must_change_password = False
            user.failed_login_count = 0
            user.locked_until = None
            user.session_revision += 1
            user.updated_at = datetime.now(timezone.utc)
            return user

    def authenticate(self, username: str, password: str) -> User:
        now = datetime.now(timezone.utc)
        with session_scope() as session:
            user = session.scalar(
                select(User)
                .where(User.username == username.strip().lower())
                .with_for_update()
            )
            if user is None or not user.is_active:
                raise AuthError(_GENERIC)
            locked = user.locked_until
            if locked is not None and locked.tzinfo is None:
                locked = locked.replace(tzinfo=timezone.utc)
            if locked is not None and locked > now:
                raise AuthError(_GENERIC)
            if locked is not None:
                user.locked_until = None
                user.failed_login_count = 0
            try:
                ok = self.hasher.verify(user.password_hash, password)
            except (VerifyMismatchError, InvalidHashError):
                ok = False
            if not ok:
                user.failed_login_count += 1
                if user.failed_login_count >= self.max_failures:
                    user.locked_until = now + timedelta(minutes=self.lockout_minutes)
                user.updated_at = now
                failed = True
            else:
                user.failed_login_count = 0
                user.locked_until = None
                user.last_login_at = now
                user.updated_at = now
                if self.hasher.check_needs_rehash(user.password_hash):
                    user.password_hash = self.hasher.hash(password)
                failed = False
        if failed:
            raise AuthError(_GENERIC)
        return user
