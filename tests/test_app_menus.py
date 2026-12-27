"""The search row and the radar's add box: the controls that left the sidebar."""
from streamlit.testing.v1 import AppTest

from stockanalyzer import swingwatch, watchlist
from stockanalyzer.auth import AuthService
from stockanalyzer.db.models import Base
from stockanalyzer.db.session import configure_engine

PASSWORD = "correct horse battery staple"


def _signed_in(tmp_path, monkeypatch, page="history"):
    """A signed-in app. On the Analyzer page nothing is tracked or analyzed yet, so
    no page here needs market data."""
    database_url = f"sqlite:///{tmp_path / 'ui-menus.db'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("APP_ENV", "development")
    engine = configure_engine(database_url)
    Base.metadata.create_all(engine)
    user = AuthService().create_user("trader", PASSWORD)
    app = AppTest.from_file("app.py")
    app.query_params["page"] = page
    app.run(timeout=30)
    app.text_input[0].set_value("trader")
    app.text_input[1].set_value(PASSWORD)
    next(b for b in app.button if b.label == "Sign in").click().run(timeout=30)
    return app, engine, user.id


def test_search_row_is_on_the_analyzer_page_and_not_in_the_sidebar(tmp_path, monkeypatch):
    app, engine, _ = _signed_in(tmp_path, monkeypatch, page="analyze")
    assert app.session_state.page == "analyze"
    assert "Ticker symbol" in [t.label for t in app.text_input]
    assert [t.label for t in app.sidebar.text_input] == []
    assert any(b.label == "Analyze" for b in app.button)
    assert not any(b.label == "Analyze" for b in app.sidebar.button)
    engine.dispose()


def test_other_pages_have_no_search_row_and_keep_the_typed_ticker(tmp_path, monkeypatch):
    app, engine, _ = _signed_in(tmp_path, monkeypatch, page="analyze")
    next(t for t in app.text_input if t.label == "Ticker symbol").set_value("NVDA")
    app.session_state.submitted = False
    for page in ("history", "info", "history"):
        app.button(key=f"nav_{page}").click().run(timeout=30)
        app.session_state.submitted = False      # Enter analyzes; no market data here
        assert app.session_state.page == page
        assert "Ticker symbol" not in [t.label for t in app.text_input]
        assert not any(b.label in ("Analyze", "Follow", "Following") for b in app.button)
        assert app.session_state.ticker == "NVDA"
    app.button(key="nav_analyze").click().run(timeout=30)
    assert next(t for t in app.text_input if t.label == "Ticker symbol").value == "NVDA"
    engine.dispose()


def test_follow_button_adds_a_chip_for_the_typed_ticker(tmp_path, monkeypatch):
    app, engine, user_id = _signed_in(tmp_path, monkeypatch, page="analyze")
    assert watchlist.load(user_id=user_id) == []
    next(b for b in app.button if b.label == "Follow").click().run(timeout=30)
    assert watchlist.load(user_id=user_id) == ["MSFT"]      # the default ticker
    assert any(b.label == "Following" for b in app.button)
    assert any(b.label == "MSFT" for b in app.button)        # its quick-pick chip
    next(b for b in app.button if b.label == "Following").click().run(timeout=30)
    assert watchlist.load(user_id=user_id) == []
    engine.dispose()


def test_sidebar_keeps_only_the_analysis_settings(tmp_path, monkeypatch):
    app, engine, _ = _signed_in(tmp_path, monkeypatch)
    assert [r.label for r in app.sidebar.radio] == ["Your situation", "Strategy", "Source"]
    assert [t.label for t in app.sidebar.toggle] == ["Live mode (real-time)",
                                                     "Show frame timings"]
    assert not any(b.label == "Track" for b in app.sidebar.button)
    engine.dispose()


def test_swingwatch_add_is_what_the_radar_box_calls(book_db, owner):
    # The box itself sits on the Analyzer page, which needs market data to
    # render; this pins the call it makes.
    swingwatch.add(" nvda ", user_id=owner)
    assert swingwatch.load(user_id=owner) == ["NVDA"]
