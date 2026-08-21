"""Tests for the console page and asset routes."""

from __future__ import annotations

from flask import Flask, g

from enterprise.workspaces.console import (
    CONSOLE_ASSET_URL,
    CONSOLE_CSS_URL,
    register_console,
)


def test_console_asset_urls_point_at_extension_owned_routes():
    assert CONSOLE_ASSET_URL == "/extensions/enterprise/workspaces/console.js"
    assert CONSOLE_CSS_URL == "/extensions/enterprise/workspaces/console.css"


def test_register_console_idempotent_and_served():
    app = Flask(__name__)

    assert register_console(app) is True
    assert register_console(app) is True

    client = app.test_client()
    resp = client.get("/workspaces/")
    # Not registered as a plain function: protected by login_required ->
    # anonymous users are redirected to the login page; assert we got *a*
    # response, not 404.
    assert resp.status_code != 404

    urls = {rule.rule for rule in app.url_map.iter_rules()}
    assert "/workspaces/" in urls
    assert "/extensions/enterprise/workspaces/console.js" in urls
    assert "/extensions/enterprise/workspaces/console.css" in urls


class _FakeUser:
    is_authenticated = True


def _authed_app():
    app = Flask(__name__)
    assert register_console(app) is True

    @app.before_request
    def _set_user():
        g.user = _FakeUser()

    return app


def test_console_assets_anonymous_401_json():
    app = Flask(__name__)
    assert register_console(app) is True
    client = app.test_client()

    for path in (
        "/extensions/enterprise/workspaces/console.js",
        "/extensions/enterprise/workspaces/console.css",
    ):
        resp = client.get(path)
        assert resp.status_code == 401
        assert resp.is_json
        assert resp.get_json() == {"message": "Authentication required"}


def test_console_assets_authenticated_served():
    app = _authed_app()
    client = app.test_client()

    for path, mimetype in (
        ("/extensions/enterprise/workspaces/console.js", "text/javascript"),
        ("/extensions/enterprise/workspaces/console.css", "text/css"),
    ):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.mimetype == mimetype
        assert len(resp.data) > 0
        # Real bundle content (the JS chunk is ~1MB), not an error page.
        assert len(resp.data) > 1000


def test_console_page_uses_extension_owned_asset_urls():
    app = _authed_app()
    client = app.test_client()

    resp = client.get("/workspaces/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert CONSOLE_ASSET_URL in html
    assert CONSOLE_CSS_URL in html
    assert "/api/v1/extensions/enterprise/workspaces/console.js" not in html
