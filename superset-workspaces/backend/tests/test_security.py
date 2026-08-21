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

"""
Derived FAB role sync tests (ADR-004).

Runs against the same FAB harness as the API tests: a real
Flask-AppBuilder app with SQLite, real ``ab_user``/``ab_role`` tables,
and the DAO session pointed at the same engine.
"""

from __future__ import annotations

import pytest

from enterprise.workspaces.daos import (
    MembershipDAO,
    WorkspaceDAO,
    set_session_factory,
)
from enterprise.workspaces.security import (
    ROLE_PREFIX,
    derived_role_name,
    get_user_info,
    is_derived_role,
    resolve_user_id,
    sync_all,
    sync_user,
    sync_workspace,
)


@pytest.fixture(scope="module")
def fab_app(tmp_path_factory):
    from flask import Flask
    from flask_appbuilder import AppBuilder
    from flask_appbuilder.models.sqla import Base as FABBase
    from flask_appbuilder.models.sqla.base import SQLA

    db_path = tmp_path_factory.mktemp("fab") / "security.db"
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY="test-secret",
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{db_path}",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        WTF_CSRF_ENABLED=False,
    )
    db = SQLA(app)
    with app.app_context():
        appbuilder = AppBuilder(app, db.session)
        FABBase.metadata.create_all(db.engine)

        gamma = appbuilder.sm.find_role("Gamma") or appbuilder.sm.add_role("Gamma")
        for username, email in (
            ("u1", "u1@example.com"),
            ("u2", "u2@example.com"),
            ("u3", "u3@example.com"),
        ):
            appbuilder.sm.add_user(
                username=username,
                first_name="Unit",
                last_name="Test",
                email=email,
                password="pw",
                role=gamma,
            )
        set_session_factory(lambda: db.session)

    yield app
    with app.app_context():
        set_session_factory(None)


@pytest.fixture()
def clean(fab_app):
    """Wipe extension tables, derived roles, and seeded permission rows
    between tests; keeps the application context open for the duration."""
    from flask_appbuilder.security.sqla.models import (
        Permission,
        PermissionView,
        Role,
        User,
        ViewMenu,
    )

    with fab_app.app_context():
        db = fab_app.extensions["sqlalchemy"].session
        for user in db.query(User).filter(User.username.in_(["u1", "u2", "u3"])):
            user.roles = [r for r in user.roles if not is_derived_role(r.name)]
        for role in db.query(Role).filter(Role.name.like(f"{ROLE_PREFIX}%")):
            db.delete(role)
        from enterprise.workspaces.models import (
            AuditLog,
            Membership,
            Team,
            Workspace,
            WorkspaceAsset,
        )

        db.query(AuditLog).delete()
        db.query(WorkspaceAsset).delete()
        db.query(Membership).delete()
        db.query(Workspace).delete()
        db.query(Team).delete()
        db.query(PermissionView).delete()
        db.query(Permission).delete()
        db.query(ViewMenu).delete()
        db.commit()
        yield


def _session(fab_app):
    return fab_app.extensions["sqlalchemy"].session


def _seed_permission(session, action: str, view_menu: str):
    """Create (idempotently) a FAB PermissionView row in the harness."""
    from flask_appbuilder.security.sqla.models import (
        Permission,
        PermissionView,
        ViewMenu,
    )

    perm = session.query(Permission).filter(Permission.name == action).first()
    if perm is None:
        perm = Permission(name=action)
        session.add(perm)
    vm = session.query(ViewMenu).filter(ViewMenu.name == view_menu).first()
    if vm is None:
        vm = ViewMenu(name=view_menu)
        session.add(vm)
    pv = (
        session.query(PermissionView)
        .filter(
            PermissionView.permission.has(Permission.name == action),
            PermissionView.view_menu.has(ViewMenu.name == view_menu),
        )
        .first()
    )
    if pv is None:
        pv = PermissionView(permission=perm, view_menu=vm)
        session.add(pv)
    session.flush()
    return pv


def _derived_role_perms(fab_app, role_name: str) -> set[tuple[str, str]]:
    from flask_appbuilder.security.sqla.models import Role

    db = _session(fab_app)
    db.expire_all()
    role = db.query(Role).filter(Role.name == role_name).one()
    return {(pv.permission.name, pv.view_menu.name) for pv in role.permissions}


def _role_names(fab_app, username: str) -> set[str]:
    from flask_appbuilder.security.sqla.models import User

    db = _session(fab_app)
    db.expire_all()
    user = db.query(User).filter(User.username == username).one()
    return {r.name for r in user.roles}


# ---------------------------------------------------------------------------
# Unit: derived role naming
# ---------------------------------------------------------------------------


def test_derived_role_name():
    assert derived_role_name("prod-finance", "editor") == "[WS:prod-finance]:editor"


def test_is_derived_role():
    assert is_derived_role("[WS:prod]:viewer")
    assert not is_derived_role("Gamma")
    assert not is_derived_role("CustomAnalyst")


# ---------------------------------------------------------------------------
# User lookup helpers
# ---------------------------------------------------------------------------


def test_resolve_user_id(fab_app, clean):
    user_id = resolve_user_id("u1")
    assert isinstance(user_id, int)
    # Case-insensitive match.
    assert resolve_user_id("U1") == user_id
    assert resolve_user_id("nobody") is None


def test_get_user_info(fab_app, clean):
    user_id = resolve_user_id("u1")
    assert get_user_info(user_id) == {
        "username": "u1",
        "email": "u1@example.com",
    }
    assert get_user_info(999999) is None


# ---------------------------------------------------------------------------
# sync_user
# ---------------------------------------------------------------------------


def test_sync_user_creates_derived_role_and_keeps_gamma(fab_app, clean):
    ws = WorkspaceDAO.create("prod", "Prod")
    MembershipDAO.upsert(ws.id, resolve_user_id("u1"), "editor")

    changed = sync_user(resolve_user_id("u1"))
    assert changed is True
    roles = _role_names(fab_app, "u1")
    assert "[WS:prod]:editor" in roles
    # Non-derived roles survive.
    assert "Gamma" in roles


def test_sync_user_idempotent(fab_app, clean):
    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "viewer")

    assert sync_user(user_id) is True
    roles_before = _role_names(fab_app, "u1")
    assert sync_user(user_id) is False
    assert _role_names(fab_app, "u1") == roles_before


def test_sync_user_removes_derived_role(fab_app, clean):
    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "viewer")
    sync_user(user_id)

    MembershipDAO.delete(ws.id, user_id)
    assert sync_user(user_id) is True
    roles = _role_names(fab_app, "u1")
    assert "[WS:prod]:viewer" not in roles
    assert "Gamma" in roles


def test_sync_user_changes_role(fab_app, clean):
    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "viewer")
    sync_user(user_id)

    MembershipDAO.upsert(ws.id, user_id, "admin")
    assert sync_user(user_id) is True
    roles = _role_names(fab_app, "u1")
    assert "[WS:prod]:admin" in roles
    assert "[WS:prod]:viewer" not in roles


def test_sync_user_multiple_workspaces(fab_app, clean):
    a = WorkspaceDAO.create("a", "A")
    b = WorkspaceDAO.create("b", "B")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(a.id, user_id, "viewer")
    MembershipDAO.upsert(b.id, user_id, "editor")

    sync_user(user_id)
    roles = _role_names(fab_app, "u1")
    assert roles == {"[WS:a]:viewer", "[WS:b]:editor", "Gamma"}

    MembershipDAO.delete(a.id, user_id)
    sync_user(user_id)
    assert _role_names(fab_app, "u1") == {"[WS:b]:editor", "Gamma"}


def test_sync_user_unknown_user_is_noop(fab_app, clean):
    assert sync_user(999999) is False


# ---------------------------------------------------------------------------
# Derived-role capability injection
# ---------------------------------------------------------------------------


def test_derived_editor_gets_write_and_sqllab_perms(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_write", "Dashboard"),
        ("can_write", "Chart"),
        ("can_write", "Dataset"),
        ("can_write", "Database"),
        ("can_write", "SavedQuery"),
        ("can_sqllab", "Superset"),
        ("can_sqllab_history", "Superset"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "editor")
    assert sync_user(user_id) is True

    pairs = _derived_role_perms(fab_app, "[WS:prod]:editor")
    assert ("can_write", "Dashboard") in pairs
    assert ("can_write", "Chart") in pairs
    assert ("can_sqllab", "Superset") in pairs
    assert ("can_sqllab_history", "Superset") in pairs
    assert len(pairs) == 7


def test_derived_admin_gets_same_capabilities_as_editor(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_write", "Dashboard"),
        ("can_sqllab", "Superset"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "admin")
    assert sync_user(user_id) is True

    pairs = _derived_role_perms(fab_app, "[WS:prod]:admin")
    assert ("can_write", "Dashboard") in pairs
    assert ("can_sqllab", "Superset") in pairs


def test_derived_viewer_gets_read_only_perms(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_read", "Dashboard"),
        ("can_read", "Chart"),
        ("can_read", "Dataset"),
        ("can_read", "Database"),
        ("can_read", "SavedQuery"),
        ("can_write", "Dashboard"),
        ("can_sqllab", "Superset"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "viewer")
    assert sync_user(user_id) is True

    pairs = _derived_role_perms(fab_app, "[WS:prod]:viewer")
    assert ("can_read", "Dashboard") in pairs
    assert ("can_read", "SavedQuery") in pairs
    assert ("can_write", "Dashboard") not in pairs
    assert ("can_sqllab", "Superset") not in pairs
    assert len(pairs) == 5


def test_derived_role_skips_missing_permission_rows(fab_app, clean):
    db = _session(fab_app)
    _seed_permission(db, "can_write", "Dashboard")

    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "editor")
    assert sync_user(user_id) is True

    pairs = _derived_role_perms(fab_app, "[WS:prod]:editor")
    assert pairs == {("can_write", "Dashboard")}


def test_sync_user_heals_permissions_on_existing_role(fab_app, clean):
    db = _session(fab_app)
    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "editor")
    assert sync_user(user_id) is True
    assert _derived_role_perms(fab_app, "[WS:prod]:editor") == set()

    _seed_permission(db, "can_write", "Dashboard")
    assert sync_user(user_id) is False  # role set unchanged
    pairs = _derived_role_perms(fab_app, "[WS:prod]:editor")
    assert pairs == {("can_write", "Dashboard")}


def test_derived_admin_gets_rls_perms(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_read", "Row Level Security"),
        ("can_write", "Row Level Security"),
        ("menu_access", "Row Level Security"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "admin")
    assert sync_user(user_id) is True

    pairs = _derived_role_perms(fab_app, "[WS:prod]:admin")
    assert ("can_read", "Row Level Security") in pairs
    assert ("can_write", "Row Level Security") in pairs
    assert ("menu_access", "Row Level Security") in pairs


def test_derived_editor_and_viewer_exclude_rls_perms(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_read", "Row Level Security"),
        ("can_write", "Row Level Security"),
        ("menu_access", "Row Level Security"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    editor_id = resolve_user_id("u1")
    viewer_id = resolve_user_id("u2")
    MembershipDAO.upsert(ws.id, editor_id, "editor")
    MembershipDAO.upsert(ws.id, viewer_id, "viewer")
    assert sync_user(editor_id) is True
    assert sync_user(viewer_id) is True

    editor_pairs = _derived_role_perms(fab_app, "[WS:prod]:editor")
    viewer_pairs = _derived_role_perms(fab_app, "[WS:prod]:viewer")
    assert ("can_read", "Row Level Security") not in editor_pairs
    assert ("can_write", "Row Level Security") not in editor_pairs
    assert ("can_read", "Row Level Security") not in viewer_pairs


def test_derived_admin_gets_settings_pairs_and_security_menu(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_read", "CssTemplate"),
        ("can_write", "CssTemplate"),
        ("menu_access", "CSS Templates"),
        ("can_read", "Theme"),
        ("can_write", "Theme"),
        ("menu_access", "Themes"),
        ("can_read", "Annotation"),
        ("can_write", "Annotation"),
        ("menu_access", "Annotation Layers"),
        ("menu_access", "Databases"),
        ("menu_access", "Data"),
        ("menu_access", "Manage"),
        ("menu_access", "Security"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "admin")
    assert sync_user(user_id) is True

    pairs = _derived_role_perms(fab_app, "[WS:prod]:admin")
    assert ("can_write", "CssTemplate") in pairs
    assert ("can_write", "Theme") in pairs
    assert ("can_write", "Annotation") in pairs
    assert ("menu_access", "CSS Templates") in pairs
    assert ("menu_access", "Themes") in pairs
    assert ("menu_access", "Annotation Layers") in pairs
    assert ("menu_access", "Databases") in pairs
    assert ("menu_access", "Data") in pairs
    assert ("menu_access", "Manage") in pairs
    assert ("menu_access", "Security") in pairs


def test_derived_editor_gets_settings_write_pairs(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_read", "CssTemplate"),
        ("can_write", "CssTemplate"),
        ("can_read", "Theme"),
        ("can_write", "Theme"),
        ("can_read", "Annotation"),
        ("can_write", "Annotation"),
        ("menu_access", "CSS Templates"),
        ("menu_access", "Databases"),
        ("menu_access", "Data"),
        ("menu_access", "Manage"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "editor")
    assert sync_user(user_id) is True

    pairs = _derived_role_perms(fab_app, "[WS:prod]:editor")
    assert ("can_write", "CssTemplate") in pairs
    assert ("can_write", "Theme") in pairs
    assert ("can_write", "Annotation") in pairs
    assert ("menu_access", "CSS Templates") in pairs
    assert ("menu_access", "Databases") in pairs
    assert ("menu_access", "Data") in pairs
    assert ("menu_access", "Manage") in pairs
    assert ("menu_access", "Security") not in pairs


def test_derived_viewer_gets_settings_read_only_pairs(fab_app, clean):
    db = _session(fab_app)
    for action, vm in (
        ("can_read", "CssTemplate"),
        ("can_read", "Theme"),
        ("can_read", "Annotation"),
        ("can_write", "CssTemplate"),
        ("menu_access", "CSS Templates"),
    ):
        _seed_permission(db, action, vm)

    ws = WorkspaceDAO.create("prod", "Prod")
    user_id = resolve_user_id("u1")
    MembershipDAO.upsert(ws.id, user_id, "viewer")
    assert sync_user(user_id) is True

    pairs = _derived_role_perms(fab_app, "[WS:prod]:viewer")
    assert ("can_read", "CssTemplate") in pairs
    assert ("can_read", "Theme") in pairs
    assert ("can_read", "Annotation") in pairs
    assert ("can_write", "CssTemplate") not in pairs
    assert ("menu_access", "CSS Templates") not in pairs


# ---------------------------------------------------------------------------
# sync_workspace / sync_all
# ---------------------------------------------------------------------------


def test_sync_workspace_reconciles_all_members(fab_app, clean):
    ws = WorkspaceDAO.create("team", "Team")
    u1 = resolve_user_id("u1")
    u2 = resolve_user_id("u2")
    MembershipDAO.upsert(ws.id, u1, "editor")
    MembershipDAO.upsert(ws.id, u2, "viewer")

    assert sync_workspace("team") == 2
    assert "[WS:team]:editor" in _role_names(fab_app, "u1")
    assert "[WS:team]:viewer" in _role_names(fab_app, "u2")


def test_sync_workspace_unknown_slug_returns_zero(fab_app, clean):
    assert sync_workspace("nope") == 0


def test_sync_all_reconciles_orphaned_derived_roles(fab_app, clean):
    ws = WorkspaceDAO.create("ghost", "Ghost")
    user_id = resolve_user_id("u3")
    MembershipDAO.upsert(ws.id, user_id, "viewer")
    sync_user(user_id)

    # Simulate a membership removed out-of-band (no sync_user call).
    _session(fab_app).query(
        __import__("enterprise.workspaces.models", fromlist=["Membership"]).Membership
    ).delete()
    _session(fab_app).commit()
    assert "[WS:ghost]:viewer" in _role_names(fab_app, "u3")

    assert sync_all() >= 1
    assert "[WS:ghost]:viewer" not in _role_names(fab_app, "u3")
    assert "Gamma" in _role_names(fab_app, "u3")
