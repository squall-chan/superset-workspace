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

"""Tests for context resolution and scoping primitives."""

from __future__ import annotations

from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import sessionmaker

from flask_appbuilder.models.sqla import Base as FABBase

from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO, set_session_factory
from enterprise.workspaces.models import MembershipRole, WorkspaceAsset
from enterprise.workspaces.scoping import (
    ADMIN_ROLE_NAME,
    apply_workspace_scoping,
    invalidate_role_cache,
    is_admin_user,
    link_from_redirect_location,
    link_imported_dashboards,
    linked_asset_ids,
    membership_role,
    resolve_context,
)


class _FakeRole:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeUser:
    def __init__(self, roles: list[_FakeRole], id: int | None = None) -> None:
        self.roles = roles
        self.id = id
        self.is_authenticated = True


def test_membership_role_cached_and_invalidated(session):
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.EDITOR)
    assert membership_role(ws.id, 7) == MembershipRole.EDITOR
    invalidate_role_cache(ws.id, 7)
    assert membership_role(ws.id, 9) is None


def test_is_admin_user_checks_admin_role():
    assert is_admin_user(_FakeUser([_FakeRole(ADMIN_ROLE_NAME)])) is True
    assert is_admin_user(_FakeUser([_FakeRole("Gamma")])) is False


def test_resolve_context_workspace_and_picker(session):
    ws = WorkspaceDAO.create(slug="beta", title="Beta")
    ctx = resolve_context(workspace=ws, user=_FakeUser([_FakeRole("Gamma")]))
    assert ctx == {"mode": "workspace", "workspace": ws, "role": None}


def test_resolve_context_picker_for_authenticated():
    admin = _FakeUser([_FakeRole(ADMIN_ROLE_NAME)])
    user = _FakeUser([_FakeRole("Gamma")])
    assert resolve_context(workspace=None, user=admin) == {
        "mode": "picker",
        "workspace": None,
        "role": None,
    }
    assert resolve_context(workspace=None, user=user) == {
        "mode": "picker",
        "workspace": None,
        "role": None,
    }


def test_resolve_context_superuser_gets_admin_role(session):
    ws = WorkspaceDAO.create(slug="orbita", title="Orbita")
    admin = _FakeUser([_FakeRole(ADMIN_ROLE_NAME)], id=999)
    gamma = _FakeUser([_FakeRole("Gamma")], id=999)
    assert resolve_context(workspace=ws, user=admin) == {
        "mode": "workspace",
        "workspace": ws,
        "role": "admin",
    }
    assert resolve_context(workspace=ws, user=gamma) == {
        "mode": "workspace",
        "workspace": ws,
        "role": None,
    }


def test_linked_asset_ids(session):
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    ws2 = WorkspaceDAO.create(slug="globex", title="Globex")
    session.add(WorkspaceAsset(workspace_id=ws.id, asset_type="dashboard", asset_id=11))
    session.add(WorkspaceAsset(workspace_id=ws2.id, asset_type="dashboard", asset_id=22))
    session.add(WorkspaceAsset(workspace_id=ws.id, asset_type="chart", asset_id=33))
    session.commit()
    assert linked_asset_ids(ws.id, "dashboard") == {11}
    assert linked_asset_ids(ws.id, "chart") == {33}
    assert linked_asset_ids(ws.id, "database") == set()


def test_apply_workspace_scoping(session, engine):
    class FakeAsset(FABBase):
        __tablename__ = "ws_test_fake_asset"
        id = Column(Integer, primary_key=True)
        name = Column(String(64))

    FABBase.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    set_session_factory(lambda: s)
    s.add_all([FakeAsset(id=1, name="a"), FakeAsset(id=2, name="b"), FakeAsset(id=3, name="c")])
    s.commit()

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    session.add(WorkspaceAsset(workspace_id=ws.id, asset_type="fake", asset_id=2))
    session.commit()

    # picker mode -> empty (even though the table holds rows)
    ctx = {"mode": "picker", "workspace": None, "role": None}
    scoped = apply_workspace_scoping(s.query(FakeAsset), FakeAsset, "fake", ctx)
    assert scoped.all() == []

    # workspace mode, non-member (role None) -> empty
    ctx = {"mode": "workspace", "workspace": ws, "role": None}
    scoped = apply_workspace_scoping(s.query(FakeAsset), FakeAsset, "fake", ctx)
    assert scoped.all() == []

    # workspace mode with a role -> linked ids only
    ctx = {"mode": "workspace", "workspace": ws, "role": "viewer"}
    scoped = apply_workspace_scoping(s.query(FakeAsset), FakeAsset, "fake", ctx)
    assert [r.id for r in scoped.all()] == [2]

    set_session_factory(None)


def test_install_read_scoping_wraps_apply(monkeypatch):
    from enterprise.workspaces import scoping

    class FakeFilter:
        @classmethod
        def apply(cls, query, value):
            return query

    def fake_import(name, _FakeFilter=FakeFilter):
        class Module:
            FakeFilter = _FakeFilter

        return Module()

    monkeypatch.setattr(scoping, "RESOURCES", {"fake": ("no.such.module", "FakeFilter")})
    monkeypatch.setattr(
        "enterprise.workspaces.scoping.importlib",
        type("M", (), {"import_module": staticmethod(fake_import)})(),
    )
    scoping._READ_SCOPING_INSTALLED = False
    assert scoping.install_read_scoping() is True
    # functools.wraps preserved the original on the wrapped function.
    assert FakeFilter.apply.__wrapped__ is not None


def test_read_scoping_wrap_behavior(monkeypatch, session, engine):
    from sqlalchemy import Column, Integer, String
    from sqlalchemy.orm import sessionmaker

    from flask import Flask

    from flask_appbuilder.models.sqla import Base as FABBase

    from enterprise.workspaces import scoping
    from enterprise.workspaces.daos import WorkspaceDAO, set_session_factory
    from enterprise.workspaces.models import WorkspaceAsset

    class FakeAsset(FABBase):
        __tablename__ = "ws_test_fake_asset2"
        id = Column(Integer, primary_key=True)
        name = Column(String(64))

    FABBase.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    set_session_factory(lambda: s)
    s.add_all([FakeAsset(id=1, name="a"), FakeAsset(id=2, name="b"), FakeAsset(id=3, name="c")])
    s.commit()
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    session.add(WorkspaceAsset(workspace_id=ws.id, asset_type="fake", asset_id=2))
    session.commit()

    captured = {}

    class FakeFilter:
        model = FakeAsset

        def apply(self, query, value):
            captured["value"] = value
            return query
    def fake_import(name, _FakeFilter=FakeFilter):
        class Module:
            FakeFilter = _FakeFilter

        return Module()

    monkeypatch.setattr(scoping, "RESOURCES", {"fake": ("no.such.module", "FakeFilter")})
    monkeypatch.setattr(
        "enterprise.workspaces.scoping.importlib",
        type("M", (), {"import_module": staticmethod(fake_import)})(),
    )
    scoping._READ_SCOPING_INSTALLED = False
    assert scoping.install_read_scoping() is True

    app = Flask(__name__)

    # workspace mode -> only linked ids; the host filter is bypassed entirely
    # (its ``value`` argument is never consumed in workspace mode).
    ws_ctx = {"mode": "workspace", "workspace": ws, "role": "editor"}
    with app.test_request_context("/"):
        monkeypatch.setattr(scoping, "resolve_context", lambda: ws_ctx)
        result = FakeFilter().apply(s.query(FakeAsset), "x")
    assert [r.id for r in result.all()] == [2]
    assert captured == {}

    # workspace mode, non-member (role None) -> empty
    none_ctx = {"mode": "workspace", "workspace": ws, "role": None}
    with app.test_request_context("/"):
        monkeypatch.setattr(scoping, "resolve_context", lambda: none_ctx)
        result = FakeFilter().apply(s.query(FakeAsset), "x")
    assert result.all() == []

    # picker mode -> empty (even though the host filter would return rows)
    picker_ctx = {"mode": "picker", "workspace": None, "role": None}
    with app.test_request_context("/"):
        monkeypatch.setattr(scoping, "resolve_context", lambda: picker_ctx)
        result = FakeFilter().apply(s.query(FakeAsset), "x")
    assert result.all() == []

    set_session_factory(None)


def test_match_resource():
    from enterprise.workspaces.scoping import match_resource

    assert match_resource("/api/v1/dashboard/42") == ("dashboard", 42)
    assert match_resource("/api/v1/dashboard/") == ("dashboard", None)
    assert match_resource("/api/v1/chart/7") == ("chart", 7)
    assert match_resource("/api/v1/sqllab/execute/") == (None, None)
    assert match_resource("/api/v1/not-a-resource/1") == (None, None)
    assert match_resource("/extensions/enterprise/workspaces/") == (None, None)
    assert match_resource("/api/v1/css_template/") == ("css_template", None)
    assert match_resource("/api/v1/css_template/5") == ("css_template", 5)
    assert match_resource("/api/v1/theme/") == ("theme", None)
    assert match_resource("/api/v1/theme/5") == ("theme", 5)
    assert match_resource("/api/v1/annotation_layer/3") == ("annotation_layer", 3)
    assert match_resource("/api/v1/annotation_layer/3/annotation/") == (None, None)
    assert match_resource("/api/v1/annotation_layer/3/annotation/9") == (None, None)
    assert match_resource("/api/v1/theme/unset_system_default") == (None, None)


def test_decide_write_matrix():
    from enterprise.workspaces.scoping import decide_write

    editor = {"mode": "workspace", "workspace": object(), "role": "editor"}
    viewer = {"mode": "workspace", "workspace": object(), "role": "viewer"}
    admin = {"mode": "workspace", "workspace": object(), "role": "admin"}
    picker = {"mode": "picker", "workspace": None, "role": None}
    non_member = {"mode": "workspace", "workspace": object(), "role": None}

    assert decide_write("dashboard", "POST", None, admin, set()) is True
    assert decide_write("dashboard", "PATCH", 42, admin, set()) is False
    assert decide_write("dashboard", "PATCH", 42, admin, {42}) is True
    assert decide_write("dashboard", "POST", None, picker, set()) is False
    assert decide_write("dashboard", "POST", None, non_member, set()) is False
    assert decide_write("dashboard", "POST", None, viewer, {1}) is False
    assert decide_write("dashboard", "PATCH", 1, viewer, {1}) is False
    assert decide_write("dashboard", "POST", None, editor, set()) is True
    assert decide_write("dashboard", "PATCH", 42, editor, {1}) is False
    assert decide_write("dashboard", "PATCH", 42, editor, {42}) is True
    assert decide_write("dashboard", "DELETE", 42, editor, {42}) is True
    assert decide_write("dashboard", "PATCH", None, editor, {42}) is False


def test_decide_execute():
    from enterprise.workspaces.scoping import decide_execute

    editor = {"mode": "workspace", "workspace": object(), "role": "editor"}
    viewer = {"mode": "workspace", "workspace": object(), "role": "viewer"}
    admin = {"mode": "workspace", "workspace": object(), "role": "admin"}
    picker = {"mode": "picker", "workspace": None, "role": None}
    non_member = {"mode": "workspace", "workspace": object(), "role": None}

    assert decide_execute(7, admin, {7}) is True
    assert decide_execute(7, admin, {1}) is False
    assert decide_execute(7, editor, {7}) is True
    assert decide_execute(7, editor, {1}) is False
    assert decide_execute(None, editor, {7}) is False
    assert decide_execute(7, viewer, {7}) is False
    assert decide_execute(7, picker, {7}) is False
    assert decide_execute(7, non_member, {7}) is False


def test_install_write_guard_registers_hook():
    from flask import Flask

    from enterprise.workspaces.scoping import install_write_guard

    app = Flask(__name__)
    assert install_write_guard(app) is True
    assert install_write_guard(app) is True  # idempotent
    funcs = list(app.before_request_funcs.get(None, []))
    assert len(funcs) == 1


def test_filter_sqllab_databases():
    from enterprise.workspaces.scoping import filter_sqllab_databases

    dbs = {1: {"id": 1}, 2: {"id": 2}, 3: {"id": 3}}
    admin = {"mode": "workspace", "workspace": object(), "role": "admin"}
    editor = {"mode": "workspace", "workspace": object(), "role": "editor"}
    viewer = {"mode": "workspace", "workspace": object(), "role": "viewer"}
    picker = {"mode": "picker", "workspace": None, "role": None}

    assert filter_sqllab_databases(dbs, admin, {1, 3}) == {
        1: {"id": 1},
        3: {"id": 3},
    }
    assert filter_sqllab_databases(dbs, editor, {1, 3}) == {
        1: {"id": 1},
        3: {"id": 3},
    }
    assert filter_sqllab_databases(dbs, viewer, {1}) == {}
    assert filter_sqllab_databases(dbs, picker, set()) == {}
    assert filter_sqllab_databases(dbs, editor, set()) == {}


def test_install_sqllab_scoping_idempotent(monkeypatch):
    from enterprise.workspaces import scoping

    calls = []

    def fake_import(name):
        class Module:
            def bootstrap_sqllab_data(user_id):
                calls.append(user_id)
                return {1: {"id": 1}}

        return Module()

    monkeypatch.setattr(
        "enterprise.workspaces.scoping.importlib",
        type("M", (), {"import_module": staticmethod(fake_import)})(),
    )
    scoping._SQLLAB_SCOPING_INSTALLED = False
    assert scoping.install_sqllab_scoping() is True
    assert scoping.install_sqllab_scoping() is True
    mod = fake_import("x")
    result = mod.__class__.bootstrap_sqllab_data(7)
    assert result == {1: {"id": 1}}
    assert calls == [7]  # wrapped exactly once


def test_parse_created_id():
    from enterprise.workspaces.scoping import parse_created_id

    assert parse_created_id({"id": 42}) == 42
    assert parse_created_id({"result": {"id": 43}}) == 43
    assert parse_created_id({"id": "42"}) is None
    assert parse_created_id({}) is None
    assert parse_created_id(None) is None


def test_install_auto_link_registers_hook():
    from flask import Flask

    from enterprise.workspaces.scoping import install_auto_link

    app = Flask(__name__)
    assert install_auto_link(app) is True
    assert install_auto_link(app) is True
    assert len(list(app.after_request_funcs.get(None, []))) == 1


def test_auto_link_end_to_end(session):
    from flask import Flask, jsonify
    from flask import g

    from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO
    from enterprise.workspaces.models import WorkspaceAsset
    from enterprise.workspaces.scoping import install_auto_link, install_write_guard

    app = Flask(__name__)
    install_write_guard(app)
    install_auto_link(app)

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, "editor")

    @app.route("/api/v1/dashboard/", methods=("POST",))
    def fake_create():
        return jsonify({"id": 77}), 201

    class FakeUser:
        is_authenticated = True
        id = 7

    client = app.test_client()

    with app.app_context():
        with client:
            g.workspace = ws
            g.user = FakeUser()
            resp = client.post("/api/v1/dashboard/")
            assert resp.status_code == 201

    row = (
        session.query(WorkspaceAsset)
        .filter(
            WorkspaceAsset.workspace_id == ws.id,
            WorkspaceAsset.asset_type == "dashboard",
            WorkspaceAsset.asset_id == 77,
        )
        .first()
    )
    assert row is not None


def test_auto_link_links_css_template(session):
    from flask import Flask, jsonify
    from flask import g

    from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO
    from enterprise.workspaces.models import WorkspaceAsset
    from enterprise.workspaces.scoping import install_auto_link, install_write_guard

    app = Flask(__name__)
    install_write_guard(app)
    install_auto_link(app)

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, "editor")

    @app.route("/api/v1/css_template/", methods=("POST",))
    def fake_create():
        return jsonify({"id": 77}), 201

    class FakeUser:
        is_authenticated = True
        id = 7

    client = app.test_client()
    with app.app_context():
        with client:
            g.workspace = ws
            g.user = FakeUser()
            resp = client.post("/api/v1/css_template/")
            assert resp.status_code == 201

    row = (
        session.query(WorkspaceAsset)
        .filter(
            WorkspaceAsset.workspace_id == ws.id,
            WorkspaceAsset.asset_type == "css_template",
            WorkspaceAsset.asset_id == 77,
        )
        .first()
    )
    assert row is not None


def test_sqllab_execute_guard_path_variants(session):
    """The write guard must 403 for non-linked databases on both path forms.

    ``request.path`` is normalized by Flask and never carries the trailing
    slash; the guard must match ``api/v1/sqllab/execute`` (regression: the
    comparison previously used the slash-ful literal and never matched).
    """
    from flask import Flask, jsonify
    from flask import g

    from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO
    from enterprise.workspaces.models import WorkspaceAsset
    from enterprise.workspaces.scoping import install_write_guard

    app = Flask(__name__)
    install_write_guard(app)

    ws = WorkspaceDAO.create(slug="orbita", title="Orbita")
    MembershipDAO.upsert(ws.id, 7, "editor")

    @app.route("/api/v1/sqllab/execute/", methods=("POST",))
    def fake_execute():
        return jsonify({"ok": True}), 200

    class FakeUser:
        is_authenticated = True
        id = 7

    client = app.test_client()

    with app.app_context():
        with client:
            g.workspace = ws
            g.user = FakeUser()
            for path in ("/api/v1/sqllab/execute/", "/api/v1/sqllab/execute"):
                resp = client.post(
                    path, json={"database_id": 999, "sql": "SELECT 1"}
                )
                assert resp.status_code == 403, path

    with app.app_context():
        with client:
            g.workspace = ws
            g.user = FakeUser()
            link = WorkspaceAsset(workspace_id=ws.id, asset_type="database", asset_id=999)
            session.add(link)
            session.commit()
            resp = client.post(
                "/api/v1/sqllab/execute/", json={"database_id": 999, "sql": "SELECT 1"}
            )
            assert resp.status_code == 200


def test_write_guard_passes_settings_resources_to_wrappers(session):
    """The generic write guard must pass Settings resources through to their
    view-function wrappers (picker-mode host admins and bulk deletes would
    otherwise be pre-empted with a 403)."""
    from flask import Flask, g, jsonify

    from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO
    from enterprise.workspaces.scoping import install_write_guard

    app = Flask(__name__)
    install_write_guard(app)
    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, "viewer")

    @app.route("/api/v1/css_template/", methods=("POST",))
    def fake_create():
        return jsonify({"id": 5}), 201

    class ViewerUser:
        is_authenticated = True
        id = 7

    class AdminUser:
        is_authenticated = True
        id = 9
        roles = [_FakeRole("Admin")]

    client = app.test_client()
    # workspace viewer: the guard passes (the wrapper denies) -> the route
    # is reached, proving the guard does not pre-empt the wrappers.
    with app.app_context():
        with client:
            g.workspace = ws
            g.user = ViewerUser()
            assert client.post("/api/v1/css_template/").status_code == 201
    # picker host admin: the guard passes -> route reached.
    with app.app_context():
        with client:
            g.workspace = None
            g.user = AdminUser()
            assert client.post("/api/v1/css_template/").status_code == 201


# ---------------------------------------------------------------------------
# Server-side create linking (host /dashboard/new/ view)
# ---------------------------------------------------------------------------


def _editor_user():
    return _FakeUser([_FakeRole("Gamma")], id=7)


def test_link_from_redirect_location_links_for_editor(session):
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.EDITOR)
    invalidate_role_cache(ws.id, 7)

    linked = link_from_redirect_location(
        "/superset/dashboard/42/?edit=true", ws, _editor_user()
    )
    assert linked is True
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 42) is not None


def test_link_from_redirect_location_skips_viewer(session):
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.VIEWER)
    invalidate_role_cache(ws.id, 7)

    linked = link_from_redirect_location(
        "/superset/dashboard/42/?edit=true", ws, _editor_user()
    )
    assert linked is False
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 42) is None


def test_link_from_redirect_location_skips_non_member(session):
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    invalidate_role_cache(ws.id, 7)

    linked = link_from_redirect_location(
        "/superset/dashboard/42/?edit=true", ws, _editor_user()
    )
    assert linked is False
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 42) is None


def test_link_from_redirect_location_skips_non_dashboard_redirect(session):
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.EDITOR)
    invalidate_role_cache(ws.id, 7)

    linked = link_from_redirect_location(
        "/superset/welcome/", ws, _editor_user()
    )
    assert linked is False
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 42) is None


# ---------------------------------------------------------------------------
# Import linking (host /api/v1/dashboard/import/)
# ---------------------------------------------------------------------------


def test_link_imported_dashboards_links_window_for_editor(session):
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.EDITOR)
    invalidate_role_cache(ws.id, 7)

    linked = link_imported_dashboards(10, 12, ws, _editor_user())
    assert linked == 2
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 11) is not None
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 12) is not None
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 10) is None


def test_link_imported_dashboards_empty_window_is_noop(session):
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.EDITOR)
    invalidate_role_cache(ws.id, 7)

    assert link_imported_dashboards(10, 10, ws, _editor_user()) == 0
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 11) is None


def test_link_imported_dashboards_skips_viewer(session):
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.VIEWER)
    invalidate_role_cache(ws.id, 7)

    assert link_imported_dashboards(10, 12, ws, _editor_user()) == 0
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 11) is None


def test_link_imported_dashboards_skips_non_member(session):
    from enterprise.workspaces.daos import WorkspaceAssetDAO

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    invalidate_role_cache(ws.id, 7)

    assert link_imported_dashboards(10, 12, ws, _editor_user()) == 0
    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 11) is None


def test_server_create_link_after_request(session):
    """The after-request hook links a dashboard created via a server view."""
    from flask import Flask, g, redirect

    from enterprise.workspaces.daos import WorkspaceAssetDAO
    from enterprise.workspaces.scoping import _server_create_link_after_request

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.EDITOR)
    invalidate_role_cache(ws.id, 7)

    class FakeUser:
        is_authenticated = True
        id = 7

    app = Flask(__name__)
    app.after_request(_server_create_link_after_request)

    @app.route("/dashboard/new/")
    def new_dashboard():
        return redirect("/superset/dashboard/42/?edit=true", 302)

    client = app.test_client()
    client.set_cookie("ws_current", "acme")
    with app.app_context():
        with client:
            g.user = FakeUser()
            resp = client.get("/dashboard/new/")
            assert resp.status_code == 302

    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 42) is not None


def test_server_create_link_after_request_ignores_non_redirect(session):
    from flask import Flask, g

    from enterprise.workspaces.daos import WorkspaceAssetDAO
    from enterprise.workspaces.scoping import _server_create_link_after_request

    ws = WorkspaceDAO.create(slug="acme", title="Acme")
    MembershipDAO.upsert(ws.id, 7, MembershipRole.EDITOR)
    invalidate_role_cache(ws.id, 7)

    class FakeUser:
        is_authenticated = True
        id = 7

    app = Flask(__name__)
    app.after_request(_server_create_link_after_request)

    @app.route("/dashboard/list/")
    def dashboard_list():
        return "ok"

    client = app.test_client()
    client.set_cookie("ws_current", "acme")
    with app.app_context():
        with client:
            g.user = FakeUser()
            resp = client.get("/dashboard/list/")
            assert resp.status_code == 200

    assert WorkspaceAssetDAO.get(ws.id, "dashboard", 42) is None


def test_login_redirect_to_picker_rewrites_default_welcome(session):
    """A 302 to the default welcome page after login goes to the picker and
    clears a stale ``ws_current`` cookie."""
    from flask import Flask, redirect

    from enterprise.workspaces.scoping import _login_redirect_to_picker

    app = Flask(__name__)
    app.after_request(_login_redirect_to_picker)

    @app.route("/login/", methods=["POST"])
    def login():
        return redirect("/superset/welcome/", 302)

    client = app.test_client()
    client.set_cookie("ws_current", "demo")
    resp = client.post("/login/")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/workspaces/?login=1"
    cookies = resp.headers.getlist("Set-Cookie")
    assert any(
        c.startswith("ws_current=") and "Expires=Thu, 01 Jan 1970" in c
        for c in cookies
    )


def test_login_redirect_to_picker_preserves_deep_link(session):
    """An explicit ``next`` to another page survives the login redirect."""
    from flask import Flask, redirect

    from enterprise.workspaces.scoping import _login_redirect_to_picker

    app = Flask(__name__)
    app.after_request(_login_redirect_to_picker)

    @app.route("/login/", methods=["POST"])
    def login():
        return redirect("/superset/dashboard/5/", 302)

    client = app.test_client()
    resp = client.post("/login/")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/superset/dashboard/5/"


def test_login_redirect_to_picker_ignores_other_responses(session):
    """Non-redirect responses and absolute welcome URLs are handled the same
    way; ordinary pages are untouched."""
    from flask import Flask, redirect

    from enterprise.workspaces.scoping import _login_redirect_to_picker

    app = Flask(__name__)
    app.after_request(_login_redirect_to_picker)

    @app.route("/ok/")
    def ok():
        return "fine"

    @app.route("/abs/")
    def abs():
        return redirect("http://localhost:8089/superset/welcome/", 302)

    client = app.test_client()
    assert client.get("/ok/").status_code == 200
    resp = client.get("/abs/")
    assert resp.headers["Location"] == "/workspaces/?login=1"
