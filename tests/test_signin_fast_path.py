"""The sign-in screen is drawn before the engine is imported, and the theme's
button rules cover every button kind Streamlit emits."""
from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

from stockanalyzer.ui import theme

ROOT = Path(__file__).resolve().parents[1]


def test_signed_out_run_draws_the_form_without_importing_the_engine(tmp_path):
    """A fresh process, nobody signed in: the form is there and none of the heavy
    modules were needed to draw it (the background warm-up is switched off so the
    check is about the sign-in run itself)."""
    code = textwrap.dedent("""
        import sys
        sys._sa_warming = True                            # no background warm-up
        from stockanalyzer.db.models import Base
        from stockanalyzer.db.session import configure_engine
        Base.metadata.create_all(configure_engine(sys.argv[1]))
        from streamlit.testing.v1 import AppTest
        at = AppTest.from_file("app.py", default_timeout=60)
        # AppTest hands out a mock for every cookie; a real first visit has none.
        at.session_state["_cookie_off"] = True
        at.run()
        assert not at.exception, at.exception
        assert [w.label for w in at.text_input] == ["Username", "Password"]
        heavy = [m for m in ("scipy", "replay_page",
                             "stockanalyzer.pipeline", "stockanalyzer.virtualbook")
                 if m in sys.modules]
        assert not heavy, heavy
        print("ok")
    """)
    url = f"sqlite:///{tmp_path / 'signin.db'}"
    env = {"PATH": "/usr/bin:/bin", "APP_ENV": "development", "DATABASE_URL": url,
           "PYTHONPATH": str(ROOT), "HOME": str(tmp_path)}
    result = subprocess.run([sys.executable, "-c", code, url], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and "ok" in result.stdout, result.stderr[-2000:]


def test_button_rules_match_every_kind_by_prefix():
    css = theme._CSS
    # "primaryFormSubmit" (a form's submit button) and link buttons included.
    assert '[data-testid^="stBaseButton-primary"]' in css
    assert '[data-testid^="stBaseLinkButton-primary"]' in css
    assert '[data-testid^="stBaseButton-secondary"]' in css
    primary = css[css.index('[data-testid^="stBaseButton-primary"], '):]
    assert "color: var(--sa-paper)" in primary[:primary.index("}")]
    # No colour rule left that an exact match would miss on a form's button.
    assert '[data-testid="stBaseButton-secondary"] ' not in css
    assert '[data-testid="stBaseButton-primary"] {' not in css.replace(
        '.st-key-sa_nav [data-testid="stBaseButton-primary"] {', "")


def test_switch_knob_and_phone_navigation_rules_exist():
    css = theme._CSS
    assert 'input[role="switch"]' in css
    assert ".st-key-sa_topbar > :has(> .st-key-sa_nav)" in css
