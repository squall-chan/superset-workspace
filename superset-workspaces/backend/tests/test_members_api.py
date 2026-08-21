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
End-to-end tests for the workspace members API (Phase 1).

Same FAB harness as the workspaces API tests, plus real FAB users to
exercise username resolution and the derived-role sync on every write.
"""

from __future__ import annotations

import pytest

from enterprise.workspaces.api.members import WorkspaceMembersAPI
from enterprise.workspaces.daos import set_session_factory

MEMBER_PERMS = ["can_get_list", "can_post", "can_patch", "can_delete"]
WS_PERMS = ["can_post", "can_patch"]


@pytest.fixture(scope="module")
def fab_app(tmp_path_factory):
    from flask import Flask
    from flask_appbuilder import AppBuilder
    from flask_appbuilder.models.sqla import Base as FABBase
    from flask_appbuilder.models.sqla.base import SQLA

    from enterprise.workspaces.api.workspaces import WorkspacesAPI

    db_path = tmp_path_factory.mktemp("fab") / "members.db"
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

        role = appbuilder.sm.add_role("MembersAdmin")
        for perm in MEMBER_PERMS:
            pv = appbuilder.sm.add_permission_view_menu(perm, "WorkspaceMembers")
            appbuilder.sm.add_permission_role(role, pv)
        for perm in WS_PERMS:
            pv = appbuilder.sm.add_permission_view_menu(perm, "Workspaces")
            appbuilder.sm.add_permission_role(role, pv)
        appbuilder.sm.add_user(
            username="admin",
            first_name="Admin",
            last_name="User",
            email="admin@example.com",
            password="admin",
            role=role,
        )
        gamma = appbuilder.sm.find_role("Gamma") or appbuilder.sm.add_role("Gamma")
        for username, email in (
            ("alice", "alice@example.com"),
            ("bob", "bob@example.com"),
        ):
            appbuilder.sm.add_user(
                username=username,
                first_name="Member",
                last_name="User",
                email=email,
                password="pw",
                role=gamma,
            )
        appbuilder.add_api(WorkspacesAPI)
        appbuilder.add_api(WorkspaceMembersAPI)
        set_session_factory(lambda: db.session)

    yield app
    with app.app_context():
        set_session_factory(None)


@pytest.fixture()
def client(fab_app):
    from flask_appbuilder.security.sqla.models import Role, User

    from enterprise.workspaces.models import (
        AuditLog,
        Membership,
        Team,
        Workspace,
        WorkspaceAsset,
    )
    from enterprise.workspaces.security import is_derived_role

    with fab_app.app_context():
        db = fab_app.extensions["sqlalchemy"].session
        for user in db.query(User).filter(User.username.in_(["alice", "bob"])):
            user.roles = [r for r in user.roles if not is_derived_role(r.name)]
        for role in db.query(Role).filter(Role.name.like("[WS:%")):
            db.delete(role)
        db.query(AuditLog).delete()
        db.query(WorkspaceAsset).delete()
        db.query(Membership).delete()
        db.query(Workspace).delete()
        db.query(Team).delete()
        db.commit()

    with fab_app.test_client() as c:
        c.post(
            "/login/",
            data={"username": "admin", "password": "admin"},
            follow_redirects=True,
        )
        yield c


def _base(fab_app) -> str:
    return fab_app.blueprints["WorkspaceMembersAPI"].url_prefix


def _create_ws(client, slug: str, title: str = "T") -> None:
    from enterprise.workspaces.api.workspaces import WorkspacesAPI

    client.post(
        f"{fab_app_blueprint(client.application, WorkspacesAPI)}/",
        json={"slug": slug, "title": title},
    )


def fab_app_blueprint(app, api_cls) -> str:
    return app.blueprints[api_cls.__name__].url_prefix


def _roles_of(fab_app, username: str) -> set[str]:
    from flask_appbuilder.security.sqla.models import User

    db = fab_app.extensions["sqlalchemy"].session
    db.expire_all()
    user = db.query(User).filter(User.username == username).one()
    return {r.name for r in user.roles}


def _membership_id(client, base: str, slug: str, username: str) -> int:
    items = client.get(f"{base}/members?workspace_slug={slug}").json["result"]
    return next(m["id"] for m in items if m["username"] == username)


# ---------------------------------------------------------------------------
# Meta / auth
# ---------------------------------------------------------------------------


def test_api_registered_with_meta(fab_app):
    assert WorkspaceMembersAPI._extension_api_meta["id"] == "enterprise.workspaces.members"
    assert WorkspaceMembersAPI.class_permission_name == "WorkspaceMembers"


def test_anonymous_denied(fab_app):
    with fab_app.test_client() as anon:
        response = anon.get(f"{_base(fab_app)}/members")
    assert response.status_code in (401, 403)


def test_list_requires_workspace_slug(client, fab_app):
    response = client.get(f"{_base(fab_app)}/members")
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_member_syncs_role(client, fab_app):
    _create_ws(client, "team-a")
    response = client.post(
        f"{_base(fab_app)}/members",
        json={"username": "alice", "workspace_slug": "team-a", "role": "editor"},
    )
    assert response.status_code == 201
    result = response.json["result"]
    assert result["username"] == "alice"
    assert result["email"] == "alice@example.com"
    assert result["role"] == "editor"
    assert result["workspace_slug"] == "team-a"
    # Derived FAB role was created and assigned.
    assert "[WS:team-a]:editor" in _roles_of(fab_app, "alice")


def test_create_default_role_viewer(client, fab_app):
    _create_ws(client, "team-b")
    response = client.post(
        f"{_base(fab_app)}/members",
        json={"username": "alice", "workspace_slug": "team-b"},
    )
    assert response.status_code == 201
    assert response.json["result"]["role"] == "viewer"


def test_create_unknown_username_404(client, fab_app):
    _create_ws(client, "team-c")
    response = client.post(
        f"{_base(fab_app)}/members",
        json={"username": "ghost", "workspace_slug": "team-c"},
    )
    assert response.status_code == 404


def test_create_unknown_workspace_404(client, fab_app):
    response = client.post(
        f"{_base(fab_app)}/members",
        json={"username": "alice", "workspace_slug": "nope"},
    )
    assert response.status_code == 404


def test_create_hibernated_workspace_409(client, fab_app):
    _create_ws(client, "cold")
    from enterprise.workspaces.api.workspaces import WorkspacesAPI

    client.patch(f"{fab_app_blueprint(client.application, WorkspacesAPI)}/cold", json={"status": "hibernated"})
    response = client.post(
        f"{_base(fab_app)}/members",
        json={"username": "alice", "workspace_slug": "cold"},
    )
    assert response.status_code == 409


def test_create_invalid_role_400(client, fab_app):
    _create_ws(client, "team-d")
    response = client.post(
        f"{_base(fab_app)}/members",
        json={"username": "alice", "workspace_slug": "team-d", "role": "god"},
    )
    assert response.status_code == 400


def test_create_missing_fields_400(client, fab_app):
    response = client.post(f"{_base(fab_app)}/members", json={"role": "viewer"})
    assert response.status_code == 400


def test_upsert_changes_role(client, fab_app):
    _create_ws(client, "team-e")
    base = _base(fab_app)
    assert (
        client.post(
            f"{base}/members",
            json={"username": "alice", "workspace_slug": "team-e", "role": "viewer"},
        ).status_code
        == 201
    )
    second = client.post(
        f"{base}/members",
        json={"username": "alice", "workspace_slug": "team-e", "role": "admin"},
    )
    assert second.status_code == 201
    assert second.json["result"]["role"] == "admin"
    assert "[WS:team-e]:admin" in _roles_of(fab_app, "alice")
    assert "[WS:team-e]:viewer" not in _roles_of(fab_app, "alice")


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------


def test_list_creator_is_admin_member(client, fab_app):
    _create_ws(client, "empty-ws")
    response = client.get(f"{_base(fab_app)}/members?workspace_slug=empty-ws")
    assert response.status_code == 200
    # The creator is auto-added as admin (spec §3).
    by_user = {m["username"]: m for m in response.json["result"]}
    assert set(by_user) == {"admin"}
    assert by_user["admin"]["role"] == "admin"


def test_list_returns_all_members(client, fab_app):
    _create_ws(client, "team-f")
    base = _base(fab_app)
    client.post(f"{base}/members", json={"username": "alice", "workspace_slug": "team-f"})
    client.post(
        f"{base}/members",
        json={"username": "bob", "workspace_slug": "team-f", "role": "admin"},
    )
    response = client.get(f"{base}/members?workspace_slug=team-f")
    assert response.status_code == 200
    by_user = {m["username"]: m for m in response.json["result"]}
    assert set(by_user) == {"admin", "alice", "bob"}
    assert by_user["bob"]["role"] == "admin"


def test_list_unknown_workspace_404(client, fab_app):
    response = client.get(f"{_base(fab_app)}/members?workspace_slug=nope")
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Patch (role change)
# ---------------------------------------------------------------------------


def test_patch_role(client, fab_app):
    _create_ws(client, "team-g")
    base = _base(fab_app)
    client.post(f"{base}/members", json={"username": "alice", "workspace_slug": "team-g"})
    membership_id = _membership_id(client, base, "team-g", "alice")

    response = client.patch(f"{base}/members/{membership_id}", json={"role": "editor"})
    assert response.status_code == 200
    assert response.json["result"]["role"] == "editor"
    assert "[WS:team-g]:editor" in _roles_of(fab_app, "alice")
    assert "[WS:team-g]:viewer" not in _roles_of(fab_app, "alice")


def test_patch_invalid_role_400(client, fab_app):
    _create_ws(client, "team-h")
    base = _base(fab_app)
    client.post(f"{base}/members", json={"username": "alice", "workspace_slug": "team-h"})
    membership_id = _membership_id(client, base, "team-h", "alice")
    response = client.patch(f"{base}/members/{membership_id}", json={"role": "boss"})
    assert response.status_code == 400


def test_patch_missing_membership_404(client, fab_app):
    response = client.patch(f"{_base(fab_app)}/members/99999", json={"role": "editor"})
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def test_delete_member_removes_role(client, fab_app):
    _create_ws(client, "team-i")
    base = _base(fab_app)
    client.post(f"{base}/members", json={"username": "alice", "workspace_slug": "team-i"})
    membership_id = _membership_id(client, base, "team-i", "alice")

    response = client.delete(f"{base}/members/{membership_id}")
    assert response.status_code == 200
    assert "[WS:team-i]:viewer" not in _roles_of(fab_app, "alice")
    assert "Gamma" in _roles_of(fab_app, "alice")


def test_delete_missing_membership_404(client, fab_app):
    response = client.delete(f"{_base(fab_app)}/members/99999")
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Audit trail
# ---------------------------------------------------------------------------


def test_audit_trail(client, fab_app):
    from enterprise.workspaces.daos import AuditLogDAO

    _create_ws(client, "audited")
    base = _base(fab_app)
    client.post(
        f"{base}/members",
        json={"username": "alice", "workspace_slug": "audited", "role": "viewer"},
    )
    client.post(
        f"{base}/members",
        json={"username": "alice", "workspace_slug": "audited", "role": "editor"},
    )
    membership_id = _membership_id(client, base, "audited", "alice")
    client.delete(f"{base}/members/{membership_id}")

    actions = [log.action for log in AuditLogDAO.list()]
    assert actions == [
        "member.remove",
        "member.role",
        "member.add",
        "workspace.create",
    ]



