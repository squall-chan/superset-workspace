# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""Workspace-scoped Settings scoping tests (spec 2026-08-05)."""

from __future__ import annotations

import pytest

from enterprise.workspaces.daos import (
    MembershipDAO,
    WorkspaceAssetDAO,
    WorkspaceDAO,
    set_session_factory,
)


@pytest.fixture(scope="module")
def fab_app(tmp_path_factory):
    from flask import Flask
    from flask_appbuilder import AppBuilder
    from flask_appbuilder.models.sqla import Base as FABBase
    from flask_appbuilder.models.sqla.base import SQLA

    db_path = tmp_path_factory.mktemp("settings") / "security.db"
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY="test-secret",
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{db_path}",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        WTF_CSRF_ENABLED=False,
    )
    db = SQLA(app)
    with app.app_context():
        AppBuilder(app, db.session)
        FABBase.metadata.create_all(db.engine)
        set_session_factory(lambda: db.session)
    yield app
    with app.app_context():
        set_session_factory(None)


@pytest.fixture()
def clean(fab_app):
    from flask_appbuilder.security.sqla.models import (
        Permission,
        PermissionView,
        Role,
        User,
        ViewMenu,
    )

    from enterprise.workspaces.models import (
        AuditLog,
        Membership,
        Team,
        Workspace,
        WorkspaceAsset,
    )
    from enterprise.workspaces.security import ROLE_PREFIX

    with fab_app.app_context():
        db = fab_app.extensions["sqlalchemy"].session
        db.query(AuditLog).delete()
        db.query(WorkspaceAsset).delete()
        db.query(Membership).delete()
        db.query(Workspace).delete()
        db.query(Team).delete()
        for user in db.query(User).all():
            user.roles = [r for r in user.roles if not r.name.startswith(ROLE_PREFIX)]
        for role in db.query(Role).filter(Role.name.like(f"{ROLE_PREFIX}%")):
            db.delete(role)
        db.query(PermissionView).delete()
        db.query(Permission).delete()
        db.query(ViewMenu).delete()
        db.commit()
        yield


class _FakeName:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakePv:
    def __init__(self, permission: str, view_menu: str) -> None:
        self.permission = _FakeName(permission)
        self.view_menu = _FakeName(view_menu)


class _FakeRole:
    def __init__(self, name: str, permissions: list | None = None) -> None:
        self.name = name
        self.permissions = permissions if permissions is not None else []


class _FakeUser:
    def __init__(self, roles: list) -> None:
        self.roles = roles
        self.is_authenticated = True


class _FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self._data = None
        self.status_code = status

    def get_json(self):
        return self._payload

    def set_data(self, data):
        self._data = data

    def decoded(self):
        import json

        return json.loads(self._data) if self._data is not None else self._payload


def _workspace_ctx(ws, role):
    return {"mode": "workspace", "workspace": ws, "role": role}


def _picker_ctx():
    return {"mode": "picker", "workspace": None, "role": None}


# ---------------------------------------------------------------------------
# Access decision + host-permission helper
# ---------------------------------------------------------------------------


def test_has_host_permission():
    from enterprise.workspaces.settings import has_host_permission

    derived = _FakeUser([_FakeRole("[WS:acme]:admin")])
    assert has_host_permission(derived, "can_read", "CssTemplate") is False
    host = _FakeUser(
        [_FakeRole("Analyst", permissions=[_FakePv("can_read", "CssTemplate")])]
    )
    assert has_host_permission(host, "can_read", "CssTemplate") is True
    assert has_host_permission(host, "can_write", "CssTemplate") is False
    admin = _FakeUser([_FakeRole("Admin")])
    assert has_host_permission(admin, "can_write", "CssTemplate") is True
    assert has_host_permission(None, "can_read", "CssTemplate") is False


def test_decide_settings_access_matrix():
    from enterprise.workspaces.settings import decide_settings_access

    ws = object()
    editor = _workspace_ctx(ws, "editor")
    viewer = _workspace_ctx(ws, "viewer")
    admin = _workspace_ctx(ws, "admin")
    non_member = _workspace_ctx(ws, None)

    assert decide_settings_access(editor, None, write=False, perm="CssTemplate") == (True, None)
    assert decide_settings_access(admin, None, write=True, perm="CssTemplate") == (True, None)
    assert decide_settings_access(editor, None, write=True, perm="CssTemplate") == (True, None)
    allowed, msg = decide_settings_access(viewer, None, write=True, perm="CssTemplate")
    assert allowed is False and msg
    assert decide_settings_access(viewer, None, write=False, perm="CssTemplate") == (True, None)
    allowed, msg = decide_settings_access(non_member, None, write=False, perm="CssTemplate")
    assert allowed is False and msg

    derived_user = _FakeUser([_FakeRole("[WS:acme]:admin")])
    host_user = _FakeUser(
        [_FakeRole("Analyst", permissions=[_FakePv("can_read", "CssTemplate")])]
    )
    admin_user = _FakeUser([_FakeRole("Admin")])
    assert decide_settings_access(_picker_ctx(), derived_user, write=False, perm="CssTemplate")[0] is False
    assert decide_settings_access(_picker_ctx(), host_user, write=False, perm="CssTemplate") == (True, None)
    assert decide_settings_access(_picker_ctx(), admin_user, write=True, perm="CssTemplate") == (True, None)
    assert decide_settings_access(_picker_ctx(), None, write=False, perm="CssTemplate")[0] is False


# ---------------------------------------------------------------------------
# View-function wrappers
# ---------------------------------------------------------------------------


def _linked(monkeypatch, ws, *asset_ids):
    from enterprise.workspaces import settings as settings_mod

    monkeypatch.setattr(
        settings_mod,
        "linked_asset_ids",
        lambda ws_id, asset_type: set(asset_ids) if ws_id == ws.id else set(),
    )


def test_wrap_get_list_filters_linked_ids(monkeypatch, fab_app, clean):
    from enterprise.workspaces import settings as settings_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    _linked(monkeypatch, ws, 2)
    original = lambda *a, **k: _FakeResponse(
        {
            "count": 3,
            "result": [{"id": 1}, {"id": 2}, {"id": 3}],
        }
    )
    wrapped = settings_mod._wrap_settings_get_list(
        "css_template", "CssTemplate", False
    )(original)
    monkeypatch.setattr(settings_mod, "resolve_context", lambda: _workspace_ctx(ws, "editor"))
    with fab_app.test_request_context("/"):
        resp = wrapped()
    assert resp.status_code == 200
    assert [item["id"] for item in resp.decoded()["result"]] == [2]
    assert resp.decoded()["count"] == 1


def test_wrap_get_list_picker_derived_denied(monkeypatch, fab_app, clean):
    from enterprise.workspaces import settings as settings_mod

    original = lambda *a, **k: _FakeResponse({"count": 0, "result": []})
    wrapped = settings_mod._wrap_settings_get_list("theme", "Theme", False)(original)
    monkeypatch.setattr(settings_mod, "resolve_context", _picker_ctx)
    with fab_app.test_request_context("/"):
        from flask import g

        g.user = _FakeUser([_FakeRole("[WS:acme]:admin")])
        resp = wrapped()
    assert resp[1] == 403


def test_wrap_get_list_picker_host_passes(monkeypatch, fab_app, clean):
    from enterprise.workspaces import settings as settings_mod

    original = lambda *a, **k: _FakeResponse({"count": 1, "result": [{"id": 9}]})
    wrapped = settings_mod._wrap_settings_get_list("theme", "Theme", False)(original)
    monkeypatch.setattr(settings_mod, "resolve_context", _picker_ctx)
    with fab_app.test_request_context("/"):
        from flask import g

        g.user = _FakeUser([_FakeRole("Admin")])
        resp = wrapped()
    assert resp.status_code == 200
    assert resp.decoded()["count"] == 1


def test_wrap_get_list_parent_keyed_requires_linked_layer(monkeypatch, fab_app, clean):
    from enterprise.workspaces import settings as settings_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    _linked(monkeypatch, ws, 7)
    original = lambda *a, **k: _FakeResponse({"count": 1, "result": [{"id": 1}]})
    wrapped = settings_mod._wrap_settings_get_list(
        "annotation_layer", "Annotation", True
    )(original)
    monkeypatch.setattr(settings_mod, "resolve_context", lambda: _workspace_ctx(ws, "viewer"))
    with fab_app.test_request_context("/"):
        ok = wrapped(pk=7)
    assert ok.status_code == 200
    with fab_app.test_request_context("/"):
        denied = wrapped(pk=8)
    assert denied[1] == 404


def test_wrap_get_hides_unlinked(monkeypatch, fab_app, clean):
    from enterprise.workspaces import settings as settings_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    _linked(monkeypatch, ws, 2)
    original = lambda *a, **k: _FakeResponse({"id": 2})
    wrapped = settings_mod._wrap_settings_get("css_template", "CssTemplate")(original)
    monkeypatch.setattr(settings_mod, "resolve_context", lambda: _workspace_ctx(ws, "editor"))
    with fab_app.test_request_context("/"):
        ok = wrapped(pk=2)
    assert ok.status_code == 200
    with fab_app.test_request_context("/"):
        denied = wrapped(pk=3)
    assert denied[1] == 404


def test_wrap_post_denies_viewer(monkeypatch, fab_app, clean):
    from enterprise.workspaces import settings as settings_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")

    def original(*a, **k):
        raise AssertionError("must not reach original")

    wrapped = settings_mod._wrap_settings_post("css_template", "CssTemplate", False)(original)
    monkeypatch.setattr(settings_mod, "resolve_context", lambda: _workspace_ctx(ws, "viewer"))
    with fab_app.test_request_context("/", method="POST", json={}):
        resp = wrapped()
    assert resp[1] == 403


def test_wrap_post_editor_allowed_and_parent_keyed_checks_layer(
    monkeypatch, fab_app, clean
):
    from enterprise.workspaces import settings as settings_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    _linked(monkeypatch, ws, 7)
    calls = []

    def original(*a, **k):
        calls.append("called")
        return _FakeResponse({"id": 1}, 201)

    wrapped = settings_mod._wrap_settings_post("css_template", "CssTemplate", False)(original)
    monkeypatch.setattr(settings_mod, "resolve_context", lambda: _workspace_ctx(ws, "editor"))
    with fab_app.test_request_context("/", method="POST", json={}):
        ok = wrapped()
    assert ok.status_code == 201
    assert calls == ["called"]

    wrapped_parent = settings_mod._wrap_settings_post(
        "annotation_layer", "Annotation", True
    )(original)
    with fab_app.test_request_context("/", method="POST", json={}):
        ok = wrapped_parent(pk=7)
    assert ok.status_code == 201
    with fab_app.test_request_context("/", method="POST", json={}):
        denied = wrapped_parent(pk=8)
    assert denied[1] == 404


def test_wrap_put_delete_unlinked_404(monkeypatch, fab_app, clean):
    from enterprise.workspaces import settings as settings_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    _linked(monkeypatch, ws, 2)
    calls = []

    def original(*a, **k):
        calls.append("called")
        return _FakeResponse({"id": 2}, 200)

    wrapped = settings_mod._wrap_settings_put_delete("theme", "Theme")(original)
    monkeypatch.setattr(settings_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin"))
    with fab_app.test_request_context("/", method="PUT", json={}):
        ok = wrapped(pk=2)
    assert ok.status_code == 200
    assert calls == ["called"]
    with fab_app.test_request_context("/", method="PUT", json={}):
        denied = wrapped(pk=3)
    assert denied[1] == 404
    assert calls == ["called"]


def test_wrap_bulk_delete_scoped(monkeypatch, fab_app, clean):
    from enterprise.workspaces import settings as settings_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    _linked(monkeypatch, ws, 1, 2)

    def original(*a, **k):
        return _FakeResponse({"message": "Deleted"}, 200)

    wrapped = settings_mod._wrap_settings_bulk_delete(
        "annotation_layer", "Annotation"
    )(original)
    monkeypatch.setattr(settings_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin"))
    with fab_app.test_request_context("/", method="DELETE"):
        ok = wrapped(rison=[1, 2])
    assert ok.status_code == 200
    with fab_app.test_request_context("/", method="DELETE"):
        denied = wrapped(rison=[1, 3])
    assert denied[1] == 403


# ---------------------------------------------------------------------------
# Installer
# ---------------------------------------------------------------------------


def test_install_settings_scoping_wraps_views(monkeypatch):
    from flask import Flask

    from enterprise.workspaces import settings as settings_mod

    app = Flask(__name__)

    def fake_view(**kwargs):
        return "ok"

    for endpoint in (
        "CssTemplateRestApi.get_list",
        "CssTemplateRestApi.post",
        "ThemeRestApi.get",
        "AnnotationLayerRestApi.delete",
        "AnnotationRestApi.get_list",
        "AnnotationRestApi.post",
        "UnrelatedApi.get_list",
    ):
        app.view_functions[endpoint] = fake_view

    settings_mod._SETTINGS_SCOPING_INSTALLED = False
    assert settings_mod.install_settings_scoping(app) is True
    assert settings_mod.install_settings_scoping(app) is True  # idempotent
    assert app.view_functions["CssTemplateRestApi.get_list"].__wrapped__ is not None
    assert app.view_functions["AnnotationRestApi.post"].__wrapped__ is not None
    assert app.view_functions["UnrelatedApi.get_list"] is fake_view
    settings_mod._SETTINGS_SCOPING_INSTALLED = False


def test_install_settings_scoping_wraps_available_endpoints(monkeypatch):
    from flask import Flask

    from enterprise.workspaces import settings as settings_mod

    app = Flask(__name__)
    app.view_functions["CssTemplateRestApi.get_list"] = lambda **k: "ok"
    settings_mod._SETTINGS_SCOPING_INSTALLED = False
    # No AnnotationRestApi endpoints registered: the install still wraps
    # what exists and reports success (nothing failed).
    assert settings_mod.install_settings_scoping(app) is True
    assert app.view_functions["CssTemplateRestApi.get_list"].__wrapped__ is not None
    settings_mod._SETTINGS_SCOPING_INSTALLED = False


def test_wrap_settings_host_only_gate(monkeypatch, fab_app, clean):
    from enterprise.workspaces import settings as settings_mod

    def original(*a, **k):
        return _FakeResponse({"ok": True}, 200)

    wrapped = settings_mod._wrap_settings_host_only("Theme")(original)
    derived = _FakeUser([_FakeRole("[WS:acme]:admin")])
    host = _FakeUser(
        [_FakeRole("Analyst", permissions=[_FakePv("can_write", "Theme")])]
    )
    admin = _FakeUser([_FakeRole("Admin")])
    with fab_app.test_request_context("/"):
        from flask import g

        g.user = derived
        assert wrapped()[1] == 403
    with fab_app.test_request_context("/"):
        from flask import g

        g.user = host
        assert wrapped().status_code == 200
    with fab_app.test_request_context("/"):
        from flask import g

        g.user = admin
        assert wrapped().status_code == 200


def test_install_settings_scoping_wraps_host_only_theme_methods(monkeypatch):
    from flask import Flask

    from enterprise.workspaces import settings as settings_mod

    app = Flask(__name__)
    app.view_functions["ThemeRestApi.set_system_dark"] = lambda **k: "ok"
    app.view_functions["ThemeRestApi.export"] = lambda **k: "ok"
    settings_mod._SETTINGS_SCOPING_INSTALLED = False
    assert settings_mod.install_settings_scoping(app) is True
    assert app.view_functions["ThemeRestApi.set_system_dark"].__wrapped__ is not None
    assert app.view_functions["ThemeRestApi.export"].__wrapped__ is not None
    settings_mod._SETTINGS_SCOPING_INSTALLED = False
