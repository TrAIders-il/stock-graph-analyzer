"""Shared fixtures: an isolated SQLAlchemy database and a book owner.

Every test that persists trades gets its own throwaway SQLite file through the
same repositories production uses against PostgreSQL — nothing ever touches a
real database. Postgres-only behavior lives in ``test_postgres_integration.py``.
"""
from __future__ import annotations

import pytest

from stockanalyzer.auth import AuthService
from stockanalyzer.db.models import Base
from stockanalyzer.db.session import configure_engine


@pytest.fixture(autouse=True)
def _no_etf_name_lookup(monkeypatch):
    """ETF auto-linking reads fund names from the network; tests never do: every name is
    an ordinary stock unless the test says otherwise."""
    from stockanalyzer import etf_links
    monkeypatch.setattr(etf_links, "_NAME_LOOKUP", lambda ticker: [])
    etf_links._attempted.clear()
    etf_links._found.clear()


@pytest.fixture(autouse=True)
def _no_setup_bot_network(monkeypatch):
    """The live setup bots read QQQ and fund names from the network; tests never do."""
    from stockanalyzer import sectors, setup_bots
    monkeypatch.setattr(setup_bots, "market_frame", lambda *a, **k: None)
    monkeypatch.setattr(sectors, "_frames", lambda *a, **k: None)


@pytest.fixture()
def book_db(tmp_path):
    engine = configure_engine(f"sqlite:///{tmp_path / 'book.db'}")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def looked_up(user_id: str, *tickers: str) -> None:
    """Give ``tickers`` the row the worker stores for an ordinary stock. A bot may hold two
    tickers at once only when it is known what both follow."""
    from stockanalyzer.db.repositories.etf_links import EtfLinkRepository
    for t in tickers:
        EtfLinkRepository().upsert(user_id, t, t, 1.0, "plain")


@pytest.fixture()
def owner(book_db) -> str:
    """User id owning the virtual book / paper journal under test."""
    return AuthService().create_user("book-owner", "correct horse battery staple").id
