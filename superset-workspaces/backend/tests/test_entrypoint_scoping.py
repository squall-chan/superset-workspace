"""Tests for scoping registration wiring."""

from __future__ import annotations

from flask import Flask

from enterprise.workspaces.scoping import register_scoping


def test_register_scoping_on_plain_flask_app(monkeypatch):
    app = Flask(__name__)
    # Host modules (superset.*) are not importable in the unit-test env;
    # the read/sqllab installers patch those host classes, so stub them.
    monkeypatch.setattr(
        "enterprise.workspaces.scoping.install_read_scoping",
        lambda: True,
    )
    monkeypatch.setattr(
        "enterprise.workspaces.scoping.install_sqllab_scoping",
        lambda: True,
    )
    monkeypatch.setattr(
        "enterprise.workspaces.rls.install_rls_scoping",
        lambda app: True,
    )
    monkeypatch.setattr(
        "enterprise.workspaces.settings.install_settings_scoping",
        lambda app: True,
    )
    assert register_scoping(app) is True
    assert register_scoping(app) is True  # idempotent
    before = list(app.before_request_funcs.get(None, []))
    after = list(app.after_request_funcs.get(None, []))
    # resolver + write guard (resolver registered exactly once)
    assert len(before) == 2
    # REST auto-link + server-side create link + login picker redirect
    assert len(after) == 3


def test_register_scoping_failure_is_soft(monkeypatch):
    app = Flask(__name__)

    def boom(*args, **kwargs):
        raise RuntimeError("host API changed")

    monkeypatch.setattr("enterprise.workspaces.scoping.install_read_scoping", boom)
    # read-scoping failures must not raise out of register_scoping
    assert register_scoping(app) in (True, False)
