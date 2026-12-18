"""Remembered sign-in: the cookie token behind "stay signed in across reloads"."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from stockanalyzer.auth import AuthService
from stockanalyzer.db.models import BrowserSession, User
from stockanalyzer.db.session import session_scope
from stockanalyzer.user_management import UserManagementService

PASSWORD = "correct horse battery staple"


def _rows() -> list[BrowserSession]:
    with session_scope() as session:
        return list(session.scalars(select(BrowserSession)))


def test_token_resumes_the_user_and_only_its_hash_is_stored(owner):
    service = AuthService()
    token = service.start_browser_session(owner, 0, hours=12)
    assert service.resume_browser_session(token).id == owner
    (row,) = _rows()
    assert row.token_hash != token and token not in row.token_hash
    assert len(row.token_hash) == 64


def test_unknown_empty_or_oversized_tokens_fail_closed(owner):
    service = AuthService()
    service.start_browser_session(owner, 0, hours=12)
    for bad in (None, "", "not-a-token", "x" * 500, 12345):
        assert service.resume_browser_session(bad) is None


def test_expired_session_is_refused_and_removed(owner):
    service = AuthService()
    token = service.start_browser_session(owner, 0, hours=12)
    with session_scope() as session:
        row = session.scalar(select(BrowserSession))
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert service.resume_browser_session(token) is None
    assert _rows() == []


def test_log_out_forgets_only_that_browser(owner):
    service = AuthService()
    laptop = service.start_browser_session(owner, 0, hours=12)
    phone = service.start_browser_session(owner, 0, hours=12)
    service.end_browser_session(laptop)
    service.end_browser_session("unknown")      # ignored
    assert service.resume_browser_session(laptop) is None
    assert service.resume_browser_session(phone).id == owner


def test_password_change_revokes_remembered_sessions(owner):
    service = AuthService()
    token = service.start_browser_session(owner, 0, hours=12)
    changed = service.change_password(owner, PASSWORD, "another long passphrase here")
    assert changed.session_revision == 1
    assert service.resume_browser_session(token) is None


def test_admin_reset_and_disable_revoke_remembered_sessions(owner):
    service = AuthService()
    admin = service.create_user("admin", PASSWORD, is_admin=True)
    token = service.start_browser_session(owner, 0, hours=12)
    UserManagementService().reset_password(admin.id, owner, "temporary password long enough")
    assert service.resume_browser_session(token) is None

    with session_scope() as session:
        revision = session.get(User, owner).session_revision
    token = service.start_browser_session(owner, revision, hours=12)
    assert service.resume_browser_session(token).id == owner
    with session_scope() as session:
        session.get(User, owner).is_active = False
    assert service.resume_browser_session(token) is None


def test_starting_a_session_purges_expired_ones(owner):
    service = AuthService()
    service.start_browser_session(owner, 0, hours=12)
    with session_scope() as session:
        session.scalar(select(BrowserSession)).expires_at = (
            datetime.now(timezone.utc) - timedelta(hours=1))
    service.start_browser_session(owner, 0, hours=12)
    assert len(_rows()) == 1
