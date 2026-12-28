"""Installing the app on a phone's home screen: the manifest, its icons and the
script that links them to the page."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image
from streamlit.testing.v1 import AppTest

from stockanalyzer.db.models import Base
from stockanalyzer.db.session import configure_engine

STATIC = Path(__file__).resolve().parent.parent / "static"


def test_manifest_has_what_android_needs_to_install():
    manifest = json.loads((STATIC / "app.webmanifest").read_text(encoding="utf-8"))
    assert manifest["name"] and manifest["short_name"]
    assert manifest["display"] == "standalone"
    # The file lives under /app/static/, so both must be absolute to cover the app.
    assert manifest["start_url"] == manifest["scope"] == "/"
    for icon in manifest["icons"]:
        with Image.open(STATIC / icon["src"]) as image:
            assert "{}x{}".format(*image.size) == icon["sizes"]
    assert {"192x192", "512x512"} <= {i["sizes"] for i in manifest["icons"]}
    assert "maskable" in {i["purpose"] for i in manifest["icons"]}


def test_sign_in_page_links_the_manifest_once(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'phone.db'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("DEV_AUTO_LOGIN", raising=False)
    engine = configure_engine(database_url)
    Base.metadata.create_all(engine)

    def links(app) -> int:
        return sum("/app/static/app.webmanifest" in e.proto.body for e in app.get("html"))

    app = AppTest.from_file("app.py").run(timeout=30)
    assert links(app) == 1
    assert links(app.run(timeout=30)) == 0       # already in the page head
    engine.dispose()
