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

"""RLS scoping tests (spec 2026-08-05): ownership predicates, access
decision, payload validation, and the RLSRestApi wrappers."""

from __future__ import annotations

import sys
import types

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

    db_path = tmp_path_factory.mktemp("rls") / "security.db"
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
    """Wipe extension tables, derived roles, and permission rows between
    tests; keeps the application context open for the duration."""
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


def _add_derived_roles(fab_app, slug: str) -> dict[str, int]:
    """Create the three derived FAB roles; return {level: role_id}."""
    from flask_appbuilder.security.sqla.models import Role

    db = fab_app.extensions["sqlalchemy"].session
    roles = {}
    for level in ("viewer", "editor", "admin"):
        name = f"[WS:{slug}]:{level}"
        role = db.query(Role).filter(Role.name == name).first()
        if role is None:
            role = Role(name=name)
            db.add(role)
        roles[level] = role
    db.flush()
    result = {level: role.id for level, role in roles.items()}
    db.commit()
    return result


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


class _FakeRule:
    def __init__(self, role_names: list[str]) -> None:
        self.roles = [_FakeRole(n) for n in role_names]


# ---------------------------------------------------------------------------
# Pure predicates
# ---------------------------------------------------------------------------


def test_prefixed_rule_name():
    from enterprise.workspaces.rls import prefixed_rule_name

    assert prefixed_rule_name("acme", "finance") == "[WS:acme]: finance"
    assert prefixed_rule_name("acme", "  finance  ") == "[WS:acme]: finance"
    assert prefixed_rule_name("acme", "[WS:acme]: finance") == "[WS:acme]: finance"
    assert prefixed_rule_name("acme", "") == "[WS:acme]: "


def test_rls_role_names():
    from enterprise.workspaces.rls import rls_role_names

    assert rls_role_names("acme") == {
        "[WS:acme]:viewer",
        "[WS:acme]:editor",
        "[WS:acme]:admin",
    }


def test_rule_owned_by(fab_app, clean):
    from enterprise.workspaces.rls import rule_owned_by

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    assert rule_owned_by(_FakeRule(["[WS:acme]:viewer"]), ws) is True
    assert rule_owned_by(
        _FakeRule(["[WS:acme]:viewer", "[WS:acme]:admin"]), ws
    ) is True
    assert rule_owned_by(_FakeRule(["[WS:acme]:viewer", "Gamma"]), ws) is False
    assert rule_owned_by(_FakeRule(["[WS:other]:viewer"]), ws) is False
    assert rule_owned_by(_FakeRule([]), ws) is False
    assert rule_owned_by(_FakeRule(["Gamma"]), ws) is False


def test_has_global_rls_write():
    from enterprise.workspaces.rls import has_global_rls_write

    derived = _FakeUser([_FakeRole("[WS:acme]:admin")])
    assert has_global_rls_write(derived) is False
    host = _FakeUser(
        [_FakeRole("Analyst", permissions=[_FakePv("can_write", "Row Level Security")])]
    )
    assert has_global_rls_write(host) is True
    read_only = _FakeUser(
        [_FakeRole("Analyst", permissions=[_FakePv("can_read", "Row Level Security")])]
    )
    assert has_global_rls_write(read_only) is False
    mixed = _FakeUser(
        [
            _FakeRole("[WS:acme]:admin"),
            _FakeRole("Analyst", permissions=[_FakePv("can_write", "Row Level Security")]),
        ]
    )
    assert has_global_rls_write(mixed) is True
    assert has_global_rls_write(None) is False


def test_decide_rls_access_matrix():
    from enterprise.workspaces.rls import decide_rls_access

    ws = object()
    assert decide_rls_access(
        {"mode": "workspace", "workspace": ws, "role": "admin"}, None
    ) == (True, None)
    for role in ("editor", "viewer", None):
        allowed, _ = decide_rls_access(
            {"mode": "workspace", "workspace": ws, "role": role}, None
        )
        assert allowed is False, role

    admin_user = _FakeUser([_FakeRole("Admin")])
    host_rls_user = _FakeUser(
        [_FakeRole("Analyst", permissions=[_FakePv("can_write", "Row Level Security")])]
    )
    derived_user = _FakeUser([_FakeRole("[WS:acme]:admin")])
    picker = {"mode": "picker", "workspace": None, "role": None}
    assert decide_rls_access(picker, admin_user) == (True, None)
    assert decide_rls_access(picker, host_rls_user) == (True, None)
    allowed, msg = decide_rls_access(picker, derived_user)
    assert allowed is False and msg
    assert decide_rls_access(picker, None) == (
        False,
        "Enter a workspace to manage row level security",
    )


# ---------------------------------------------------------------------------
# Payload validation
# ---------------------------------------------------------------------------


def test_validate_rls_payload_ok(fab_app, clean):
    from enterprise.workspaces.rls import validate_rls_payload

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    payload = {
        "name": "finance",
        "roles": [roles["viewer"], roles["admin"]],
        "tables": [5],
        "filter_type": "Regular",
        "clause": "client_id = 9",
    }
    assert validate_rls_payload(payload, ws) == []


def test_validate_rls_payload_errors(fab_app, clean):
    from enterprise.workspaces.rls import validate_rls_payload

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    other = WorkspaceDAO.create(slug="other", title="Other")
    foreign_roles = _add_derived_roles(fab_app, "other")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)

    errors = validate_rls_payload(
        {"name": "x", "roles": [foreign_roles["viewer"]], "tables": [5]}, ws
    )
    assert any("not part of workspace acme" in e for e in errors)

    errors = validate_rls_payload(
        {"name": "x", "roles": [roles["viewer"]], "tables": [99]}, ws
    )
    assert any("not linked to workspace acme" in e for e in errors)

    errors = validate_rls_payload({"name": "x", "roles": [], "tables": [5]}, ws)
    assert "roles must not be empty" in errors

    errors = validate_rls_payload({"name": "x", "roles": [roles["viewer"]], "tables": []}, ws)
    assert "tables must not be empty" in errors

    errors = validate_rls_payload({"roles": [roles["viewer"]], "tables": [5]}, ws)
    assert "name is required" in errors

    errors = validate_rls_payload(
        {"name": "n" * 300, "roles": [roles["viewer"]], "tables": [5]}, ws
    )
    assert "name is too long" in errors

    # put mode: optional fields are not required, present ones still validated
    assert validate_rls_payload({}, ws, require_required=False) == []
    assert validate_rls_payload({"name": "  "}, ws, require_required=False) == [
        "name is required"
    ]


# ---------------------------------------------------------------------------
# JSON payload filtering (get_list / get)
# ---------------------------------------------------------------------------


def test_rule_owned_by_id(fab_app, clean, monkeypatch):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    monkeypatch.setattr(
        rls_mod,
        "get_rule",
        lambda pk: _FakeRule(["[WS:acme]:viewer"]) if pk == 7 else None,
    )
    assert rls_mod.rule_owned_by_id(7, ws) is True
    assert rls_mod.rule_owned_by_id("7", ws) is True
    assert rls_mod.rule_owned_by_id(8, ws) is False
    assert rls_mod.rule_owned_by_id("not-a-number", ws) is False
    assert rls_mod.rule_owned_by_id(None, ws) is False


# ---------------------------------------------------------------------------
# RLSRestApi method wrappers
# ---------------------------------------------------------------------------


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


def test_wrap_rls_get_list_workspace_filters(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    original = lambda self, *a, **k: _FakeResponse(
        {
            "count": 2,
            "result": [
                {"id": 1, "roles": []},
                {"id": 2, "roles": []},
            ],
        }
    )
    wrapped = rls_mod._wrap_rls_get_list(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(
        rls_mod,
        "get_rule",
        lambda pk: _FakeRule(["[WS:acme]:viewer"]) if pk == 1 else _FakeRule(["Gamma"]),
    )
    with fab_app.test_request_context("/api/v1/rowlevelsecurity/"):
        resp = wrapped(None)
    assert resp.status_code == 200
    assert resp.decoded()["count"] == 1
    assert resp.decoded()["result"][0]["id"] == 1


def test_wrap_rls_get_list_denies_workspace_non_admin(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    original = lambda self, *a, **k: _FakeResponse({"count": 0, "result": []})
    wrapped = rls_mod._wrap_rls_get_list(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "viewer")
    )
    with fab_app.test_request_context("/"):
        resp = wrapped(None)
    assert resp[1] == 403
    assert "Admin role" in resp[0].json["message"]


def test_wrap_rls_get_list_picker_derived_only_denied(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    original = lambda self, *a, **k: _FakeResponse({"count": 0, "result": []})
    wrapped = rls_mod._wrap_rls_get_list(original)
    monkeypatch.setattr(
        rls_mod,
        "resolve_context",
        lambda: {"mode": "picker", "workspace": None, "role": None},
    )
    user = _FakeUser([_FakeRole("[WS:acme]:admin")])
    with fab_app.test_request_context("/"):
        from flask import g

        g.user = user
        resp = wrapped(None)
    assert resp[1] == 403
    assert "workspace" in resp[0].json["message"]


def test_wrap_rls_get_list_picker_host_admin_passes(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    original = lambda self, *a, **k: _FakeResponse(
        {"count": 1, "result": [{"id": 9, "roles": [{"id": 1, "name": "Gamma"}]}]}
    )
    wrapped = rls_mod._wrap_rls_get_list(original)
    monkeypatch.setattr(
        rls_mod,
        "resolve_context",
        lambda: {"mode": "picker", "workspace": None, "role": None},
    )
    with fab_app.test_request_context("/"):
        from flask import g

        g.user = _FakeUser([_FakeRole("Admin")])
        resp = wrapped(None)
    assert resp.status_code == 200
    assert resp.decoded()["count"] == 1


def test_wrap_rls_get_hides_foreign_rule(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    original = lambda self, *a, **k: _FakeResponse(
        {"id": 7, "result": {"id": 7}}
    )
    wrapped = rls_mod._wrap_rls_get(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(
        rls_mod, "get_rule", lambda pk: _FakeRule(["[WS:other]:viewer"])
    )
    with fab_app.test_request_context("/"):
        resp = wrapped(None, pk=7)
    assert resp[1] == 404


def test_wrap_rls_post_prefixes_and_validates(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    calls = []

    def original(self, *a, **k):
        calls.append("called")
        return _FakeResponse({"id": 1}, 201)

    wrapped = rls_mod._wrap_rls_post(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    body = {
        "name": "finance",
        "filter_type": "Regular",
        "clause": "x = 1",
        "roles": [roles["viewer"]],
        "tables": [5],
    }
    with fab_app.test_request_context("/", method="POST", json=body):
        resp = wrapped(None)
        from flask import request

        assert request.json["name"] == "[WS:acme]: finance"
    assert calls == ["called"]


def test_wrap_rls_post_rejects_foreign_roles(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    other = WorkspaceDAO.create(slug="other", title="Other")
    foreign_roles = _add_derived_roles(fab_app, "other")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)

    def original(self, *a, **k):
        raise AssertionError("must not reach original")

    wrapped = rls_mod._wrap_rls_post(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    body = {
        "name": "finance",
        "filter_type": "Regular",
        "clause": "x = 1",
        "roles": [foreign_roles["viewer"]],
        "tables": [5],
    }
    with fab_app.test_request_context("/", method="POST", json=body):
        resp = wrapped(None)
    assert resp[1] == 422
    assert "not part of workspace acme" in resp[0].json["message"]


def test_wrap_rls_put_scope_checks_rule_ownership(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    foreign = _FakeRule(["[WS:other]:viewer"])

    def original(self, *a, **k):
        raise AssertionError("must not reach original")

    wrapped = rls_mod._wrap_rls_put(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(rls_mod, "get_rule", lambda pk: foreign)
    with fab_app.test_request_context("/", method="PUT", json={}):
        resp = wrapped(None, pk=7)
    assert resp[1] == 404


def test_wrap_rls_put_no_double_prefix(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    owned = _FakeRule(["[WS:acme]:admin"])
    calls = []

    def original(self, *a, **k):
        calls.append("called")
        return _FakeResponse({"id": 7}, 200)

    wrapped = rls_mod._wrap_rls_put(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(rls_mod, "get_rule", lambda pk: owned)
    body = {"name": "[WS:acme]: finance", "roles": [roles["admin"]], "tables": [5]}
    with fab_app.test_request_context("/", method="PUT", json=body):
        resp = wrapped(None, pk=7)
        from flask import request

        assert request.json["name"] == "[WS:acme]: finance"
    assert calls == ["called"]


def test_wrap_rls_put_requires_roles_and_tables(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    owned = _FakeRule(["[WS:acme]:admin"])

    def original(self, *a, **k):
        raise AssertionError("must not reach original")

    wrapped = rls_mod._wrap_rls_put(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(rls_mod, "get_rule", lambda pk: owned)
    body = {"name": "finance", "roles": [roles["admin"]]}
    with fab_app.test_request_context("/", method="PUT", json=body):
        resp = wrapped(None, pk=7)
    assert resp[1] == 422
    assert "roles and tables are required" in resp[0].json["message"]


def test_wrap_rls_bulk_delete_scoped(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    owned = _FakeRule(["[WS:acme]:viewer"])

    def original(self, *a, **k):
        return _FakeResponse({"message": "Deleted 1 rules"}, 200)

    wrapped = rls_mod._wrap_rls_bulk_delete(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(
        rls_mod, "get_rule", lambda pk: owned if pk == 7 else _FakeRule(["Gamma"])
    )
    with fab_app.test_request_context("/", method="DELETE"):
        ok = wrapped(None, rison=[7])
    assert ok.status_code == 200
    with fab_app.test_request_context("/", method="DELETE"):
        denied = wrapped(None, rison=[7, 8])
    assert denied[1] == 403


def test_wrap_rls_delete_scoped(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    owned = _FakeRule(["[WS:acme]:viewer"])

    def original(self, *a, **k):
        return _FakeResponse({"message": "Deleted"}, 200)

    wrapped = rls_mod._wrap_rls_delete(original)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )
    monkeypatch.setattr(
        rls_mod,
        "get_rule",
        lambda pk: owned if pk == 7 else (None if pk == 9 else _FakeRule(["Gamma"])),
    )
    with fab_app.test_request_context("/", method="DELETE"):
        ok = wrapped(None, pk="7")
    assert ok.status_code == 200
    with fab_app.test_request_context("/", method="DELETE"):
        denied = wrapped(None, pk="8")
    assert denied[1] == 404
    with fab_app.test_request_context("/", method="DELETE"):
        missing = wrapped(None, pk="9")
    assert missing[1] == 404
    with fab_app.test_request_context("/", method="DELETE"):
        bad = wrapped(None, pk="not-a-number")
    assert bad[1] == 404


def test_wrap_rls_related_filters_options(monkeypatch, fab_app, clean):
    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    monkeypatch.setattr(
        rls_mod, "resolve_context", lambda: _workspace_ctx(ws, "admin")
    )

    def original_roles(self, *a, **k):
        return _FakeResponse(
            {
                "result": [
                    {"extra": {}, "text": "[WS:acme]:viewer", "value": roles["viewer"]},
                    {"extra": {}, "text": "[WS:acme]:admin", "value": roles["admin"]},
                    {"extra": {}, "text": "Gamma", "value": 999},
                ]
            }
        )

    wrapped = rls_mod._wrap_rls_related(original_roles)
    with fab_app.test_request_context("/"):
        resp = wrapped(None, related_resource="roles")
    assert [item["text"] for item in resp.decoded()["result"]] == [
        "[WS:acme]:viewer",
        "[WS:acme]:admin",
    ]

    def original_tables(self, *a, **k):
        return _FakeResponse(
            {"result": [{"value": 5, "text": "t"}, {"value": 6, "text": "u"}]}
        )

    wrapped_t = rls_mod._wrap_rls_related(original_tables)
    with fab_app.test_request_context("/"):
        resp = wrapped_t(None, related_resource="tables")
    assert [item["value"] for item in resp.decoded()["result"]] == [5]

    def original_other(self, *a, **k):
        return _FakeResponse({"result": [{"id": 1}]})

    wrapped_o = rls_mod._wrap_rls_related(original_other)
    with fab_app.test_request_context("/"):
        resp = wrapped_o(None, related_resource="created_by")
    assert resp.decoded()["result"] == [{"id": 1}]


# ---------------------------------------------------------------------------
# Installer + write-guard backstop
# ---------------------------------------------------------------------------


def test_install_rls_scoping_wraps_methods(monkeypatch):
    from flask import Flask

    from enterprise.workspaces import rls as rls_mod

    class FakeRLSRestApi:
        def get_list(self, *a, **k):
            return None

        def get(self, *a, **k):
            return None

        def post(self, *a, **k):
            return None

        def put(self, *a, **k):
            return None

        def bulk_delete(self, *a, **k):
            return None

        def delete(self, *a, **k):
            return None

        def info(self, *a, **k):
            return None

        def related(self, *a, **k):
            return None

    module = types.ModuleType("superset.row_level_security.api")
    module.RLSRestApi = FakeRLSRestApi
    monkeypatch.setitem(sys.modules, "superset.row_level_security.api", module)

    app = Flask(__name__)
    captured_view = {"called": False}

    def fake_view(**kwargs):
        captured_view["called"] = True
        return _FakeResponse({"count": 0, "result": []})

    app.view_functions["RLSRestApi.post"] = fake_view

    rls_mod._RLS_SCOPING_INSTALLED = False
    assert rls_mod.install_rls_scoping(app) is True
    assert rls_mod.install_rls_scoping(app) is True  # idempotent
    assert FakeRLSRestApi.get_list.__wrapped__ is not None
    assert FakeRLSRestApi.post.__wrapped__ is not None
    assert FakeRLSRestApi.related.__wrapped__ is not None
    assert FakeRLSRestApi.info.__wrapped__ is not None
    assert app.view_functions["RLSRestApi.post"] is not fake_view
    assert app.view_functions["RLSRestApi.post"].__wrapped__ is not None
    rls_mod._RLS_SCOPING_INSTALLED = False


def test_install_rls_scoping_partial_failure_continues(monkeypatch):
    from flask import Flask

    from enterprise.workspaces import rls as rls_mod

    class FakeRLSRestApi:
        def get_list(self, *a, **k):
            return None

        def post(self, *a, **k):
            return None

    module = types.ModuleType("superset.row_level_security.api")
    module.RLSRestApi = FakeRLSRestApi
    monkeypatch.setitem(sys.modules, "superset.row_level_security.api", module)
    app = Flask(__name__)
    rls_mod._RLS_SCOPING_INSTALLED = False
    assert rls_mod.install_rls_scoping(app) is False
    assert FakeRLSRestApi.post.__wrapped__ is not None
    rls_mod._RLS_SCOPING_INSTALLED = False


def test_view_wrap_post_prefixes_and_denies(monkeypatch, fab_app, clean):
    from flask import Flask, g

    from enterprise.workspaces import rls as rls_mod

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    roles = _add_derived_roles(fab_app, "acme")
    WorkspaceAssetDAO.link(ws.id, "dataset", 5)
    app = Flask(__name__)
    calls = []

    def fake_view(**kwargs):
        calls.append("called")
        return _FakeResponse({"id": 9}, 201)

    app.view_functions["RLSRestApi.post"] = fake_view
    monkeypatch.setattr(
        rls_mod,
        "resolve_context",
        lambda: _workspace_ctx(ws, "admin"),
    )
    wrapped = rls_mod._wrap_rls_post(app.view_functions["RLSRestApi.post"])
    body = {
        "name": "finance",
        "filter_type": "Regular",
        "clause": "x = 1",
        "roles": [roles["viewer"]],
        "tables": [5],
    }
    with fab_app.test_request_context("/", method="POST", json=body):
        resp = wrapped()
        from flask import request

        assert request.json["name"] == "[WS:acme]: finance"
    assert calls == ["called"]

    # picker-mode denial through a view-style call (no self)
    monkeypatch.setattr(
        rls_mod,
        "resolve_context",
        lambda: {"mode": "picker", "workspace": None, "role": None},
    )
    with fab_app.test_request_context("/", method="POST", json=body):
        g.user = _FakeUser([_FakeRole("[WS:acme]:admin")])
        denied = wrapped()
    assert denied[1] == 403


def test_write_guard_rls_backstop(session):
    from flask import Flask, g

    from enterprise.workspaces.scoping import invalidate_role_cache, install_write_guard

    app = Flask(__name__)
    install_write_guard(app)
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, "admin")
    invalidate_role_cache(ws.id, 7)

    @app.route("/api/v1/rowlevelsecurity/", methods=("POST",))
    def fake_post():
        return "ok"

    @app.route("/api/v1/rowlevelsecurity/<int:pk>", methods=("PUT",))
    def fake_put(pk):
        return "ok"

    @app.route("/api/v1/rowlevelsecurity/<pk>", methods=("DELETE",))
    def fake_delete(pk):
        return "ok"

    class FakeUser:
        is_authenticated = True
        id = 7

    client = app.test_client()

    # workspace admin -> passes the backstop (method wrappers do the scoping)
    with app.app_context():
        with client:
            g.workspace = ws
            g.user = FakeUser()
            assert client.post("/api/v1/rowlevelsecurity/").status_code == 200
            assert client.put("/api/v1/rowlevelsecurity/1").status_code == 200
            assert client.delete("/api/v1/rowlevelsecurity/1").status_code == 200

    # workspace viewer -> 403
    MembershipDAO.upsert(ws.id, 7, "viewer")
    invalidate_role_cache(ws.id, 7)
    with app.app_context():
        with client:
            g.workspace = ws
            g.user = FakeUser()
            assert client.post("/api/v1/rowlevelsecurity/").status_code == 403
            assert client.delete("/api/v1/rowlevelsecurity/1").status_code == 403

    # picker + derived-only access -> 403
    class DerivedOnlyUser:
        is_authenticated = True
        id = 9
        roles = [_FakeRole("[WS:acme]:admin")]

    with app.app_context():
        with client:
            g.workspace = None
            g.user = DerivedOnlyUser()
            assert client.post("/api/v1/rowlevelsecurity/").status_code == 403

    # picker + FAB Admin -> passes
    class AdminUser:
        is_authenticated = True
        id = 9
        roles = [_FakeRole("Admin")]

    with app.app_context():
        with client:
            g.workspace = None
            g.user = AdminUser()
            assert client.post("/api/v1/rowlevelsecurity/").status_code == 200

    invalidate_role_cache(ws.id, 7)  # leave the role cache clean for other tests
