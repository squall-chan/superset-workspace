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
End-to-end tests for the teams API (Phase 5) and the ``/me`` teams payload.

Same FAB harness as the members API tests. ``root`` holds the FAB ``Admin``
role (host admin: can create teams, bypasses every team gate); ``admin``
holds the ``TeamsAdmin`` role with the teams API permissions but is *not* a
FAB admin — it exercises the team-admin membership gate; ``alice``/``bob``
are plain ``Gamma`` users.
"""

from __future__ import annotations

import pytest

from enterprise.workspaces.api.teams import TeamsAPI
from enterprise.workspaces.api.workspaces import WorkspacesAPI
from enterprise.workspaces.daos import set_session_factory

TEAM_PERMS = [
    "can_get_list",
    "can_post",
    "can_get",
    "can_patch",
    "can_add_member",
    "can_remove_member",
    "can_add_workspace",
]
WS_PERMS = ["can_get_list", "can_post", "can_get", "can_patch", "can_delete", "can_me"]


@pytest.fixture(scope="module")
def fab_app(tmp_path_factory):
    from flask import Flask
    from flask_appbuilder import AppBuilder
    from flask_appbuilder.models.sqla import Base as FABBase
    from flask_appbuilder.models.sqla.base import SQLA

    db_path = tmp_path_factory.mktemp("fab") / "teams.db"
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

        role = appbuilder.sm.add_role("TeamsAdmin")
        for perm in TEAM_PERMS:
            pv = appbuilder.sm.add_permission_view_menu(perm, "WorkspaceTeams")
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
        admin_role = appbuilder.sm.find_role("Admin") or appbuilder.sm.add_role("Admin")
        appbuilder.sm.add_user(
            username="root",
            first_name="Root",
            last_name="User",
            email="root@example.com",
            password="root",
            role=admin_role,
        )
        gamma = appbuilder.sm.find_role("Gamma") or appbuilder.sm.add_role("Gamma")
        # Members exercise the API gates (not FAB permission denial), so the
        # Gamma role carries the same view permissions as TeamsAdmin.
        for perm in TEAM_PERMS:
            pv = appbuilder.sm.add_permission_view_menu(perm, "WorkspaceTeams")
            appbuilder.sm.add_permission_role(gamma, pv)
        for perm in WS_PERMS:
            pv = appbuilder.sm.add_permission_view_menu(perm, "Workspaces")
            appbuilder.sm.add_permission_role(gamma, pv)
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
        appbuilder.add_api(TeamsAPI)
        set_session_factory(lambda: db.session)

    yield app
    with app.app_context():
        set_session_factory(None)


@pytest.fixture()
def client(fab_app):
    from flask_appbuilder.security.sqla.models import Role, User

    from enterprise.workspaces.models import (
        AuditLog,
        LdapGroupMap,
        Membership,
        Team,
        TeamMembership,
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
        db.query(LdapGroupMap).delete()
        db.query(TeamMembership).delete()
        db.query(Workspace).delete()
        db.query(Team).delete()
        db.commit()

    # No ``with test_client()`` here: the context-preserving form would keep
    # the request context (and its ``g.user``) alive for the whole test and
    # pollute additional test clients created later in the same test.
    c = fab_app.test_client()
    c.post(
        "/login/",
        data={"username": "root", "password": "root"},
        follow_redirects=True,
    )
    yield c
    c.__exit__(None, None, None)


def _login(fab_app, username: str, password: str):
    client = fab_app.test_client()
    client.post(
        "/login/",
        data={"username": username, "password": password},
        follow_redirects=True,
    )
    return client


def _base(fab_app) -> str:
    return fab_app.blueprints["TeamsAPI"].url_prefix


def _ws_base(fab_app) -> str:
    return fab_app.blueprints["WorkspacesAPI"].url_prefix


def _user_id(fab_app, username: str) -> int:
    from flask_appbuilder.security.sqla.models import User

    with fab_app.app_context():
        db = fab_app.extensions["sqlalchemy"].session
        return db.query(User).filter(User.username == username).one().id


def _create_team(client, base: str, slug: str, title: str = "T") -> None:
    assert client.post(f"{base}/teams", json={"slug": slug, "title": title}).status_code in (
        201,
        409,
    )


def _join_team(fab_app, slug: str, username: str, team_role: str) -> None:
    from enterprise.workspaces.daos import TeamDAO, TeamMembershipDAO

    with fab_app.app_context():
        team = TeamDAO.get_by_slug(slug)
        TeamMembershipDAO.upsert(team.id, _user_id(fab_app, username), team_role)


def _team_membership(fab_app, slug: str, username: str):
    from enterprise.workspaces.daos import TeamDAO, TeamMembershipDAO

    with fab_app.app_context():
        team = TeamDAO.get_by_slug(slug)
        return TeamMembershipDAO.get(team.id, _user_id(fab_app, username))


def _workspace_membership(fab_app, ws_slug: str, username: str):
    from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO

    with fab_app.app_context():
        workspace = WorkspaceDAO.get_by_slug(ws_slug)
        return MembershipDAO.get(workspace.id, _user_id(fab_app, username))


# ---------------------------------------------------------------------------
# Meta / auth
# ---------------------------------------------------------------------------


def test_api_registered_with_meta(fab_app):
    assert TeamsAPI._extension_api_meta["id"] == "enterprise.workspaces.teams"
    assert TeamsAPI.class_permission_name == "WorkspaceTeams"


def test_anonymous_denied(fab_app):
    with fab_app.test_client() as anon:
        response = anon.get(f"{_base(fab_app)}/teams")
    assert response.status_code in (401, 403)


# ---------------------------------------------------------------------------
# Create (host admin only)
# ---------------------------------------------------------------------------


def test_create_team_host_admin(client, fab_app):
    response = client.post(
        f"{_base(fab_app)}/teams", json={"slug": "acme", "title": "Acme"}
    )
    assert response.status_code == 201
    result = response.json["result"]
    assert result["slug"] == "acme"
    assert result["title"] == "Acme"
    assert result["description"] is None


def test_create_team_non_admin_forbidden(fab_app, client):
    admin = _login(fab_app, "admin", "admin")
    response = admin.post(f"{_base(fab_app)}/teams", json={"slug": "nope", "title": "N"})
    assert response.status_code == 403


def test_create_duplicate_slug_conflict(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "dup", "Dup")
    response = client.post(f"{_base(fab_app)}/teams", json={"slug": "dup", "title": "Dup2"})
    assert response.status_code == 409


def test_create_missing_fields_400(client, fab_app):
    response = client.post(f"{_base(fab_app)}/teams", json={"slug": "x"})
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------


def test_list_member_sees_own_teams_with_roles(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _create_team(client, base, "team-b", "Team B")
    _create_team(client, base, "team-c", "Team C")
    _join_team(fab_app, "team-a", "alice", "member")
    _join_team(fab_app, "team-b", "alice", "admin")

    alice = _login(fab_app, "alice", "pw")
    response = alice.get(f"{base}/teams")
    assert response.status_code == 200
    by_slug = {t["slug"]: t for t in response.json["result"]}
    assert set(by_slug) == {"team-a", "team-b"}
    assert by_slug["team-a"]["role"] == "member"
    assert by_slug["team-b"]["role"] == "admin"
    assert "team-c" not in by_slug


def test_list_admin_sees_all_teams(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _create_team(client, base, "team-b", "Team B")

    response = client.get(f"{base}/teams")
    assert response.status_code == 200
    by_slug = {t["slug"]: t for t in response.json["result"]}
    assert set(by_slug) == {"team-a", "team-b"}
    assert all(t["role"] == "admin" for t in by_slug.values())


def test_list_workspace_count(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "member")
    client.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})

    alice = _login(fab_app, "alice", "pw")
    by_slug = {t["slug"]: t for t in alice.get(f"{base}/teams").json["result"]}
    assert by_slug["team-a"]["workspace_count"] == 1
    by_root = {t["slug"]: t for t in client.get(f"{base}/teams").json["result"]}
    assert by_root["team-a"]["workspace_count"] == 1


# ---------------------------------------------------------------------------
# Detail
# ---------------------------------------------------------------------------


def test_get_team_detail_member_can_view(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "member")
    _join_team(fab_app, "team-a", "bob", "admin")
    client.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})

    alice = _login(fab_app, "alice", "pw")
    response = alice.get(f"{base}/teams/team-a")
    assert response.status_code == 200
    result = response.json["result"]
    assert result["slug"] == "team-a"
    by_user = {m["username"]: m for m in result["members"]}
    assert set(by_user) == {"alice", "bob"}
    assert by_user["bob"]["team_role"] == "admin"
    assert by_user["alice"]["email"] == "alice@example.com"
    assert by_user["alice"]["source"] == "manual"
    assert result["workspaces"] == [{"slug": "ws-a", "title": "ws-a"}]


def test_get_team_detail_non_member_403(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    admin = _login(fab_app, "admin", "admin")
    response = admin.get(f"{base}/teams/team-a")
    assert response.status_code == 403


def test_get_team_unknown_404(client, fab_app):
    response = client.get(f"{_base(fab_app)}/teams/nope")
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Patch (team admin or host admin)
# ---------------------------------------------------------------------------


def test_patch_team_team_admin_ok(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "admin", "admin")

    admin = _login(fab_app, "admin", "admin")
    response = admin.patch(
        f"{base}/teams/team-a",
        json={"title": "Team A Renamed", "default_workspace_role": "editor"},
    )
    assert response.status_code == 200
    result = response.json["result"]
    assert result["title"] == "Team A Renamed"
    assert result["default_workspace_role"] == "editor"
    assert result["slug"] == "team-a"


def test_patch_team_host_admin_ok(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    response = client.patch(f"{base}/teams/team-a", json={"title": "By Root"})
    assert response.status_code == 200
    assert response.json["result"]["title"] == "By Root"


def test_patch_team_member_403(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "member")
    alice = _login(fab_app, "alice", "pw")
    response = alice.patch(f"{base}/teams/team-a", json={"title": "Hacked"})
    assert response.status_code == 403


def test_patch_team_non_member_403(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    admin = _login(fab_app, "admin", "admin")
    response = admin.patch(f"{base}/teams/team-a", json={"title": "Hacked"})
    assert response.status_code == 403


def test_patch_team_unknown_404(client, fab_app):
    response = client.patch(f"{_base(fab_app)}/teams/nope", json={"title": "X"})
    assert response.status_code == 404


def test_patch_team_invalid_role_400(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    response = client.patch(
        f"{base}/teams/team-a", json={"default_workspace_role": "god"}
    )
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Add member (team admin)
# ---------------------------------------------------------------------------


def test_add_member_team_admin_adds_manual(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "admin", "admin")
    admin = _login(fab_app, "admin", "admin")

    response = admin.post(
        f"{base}/teams/team-a/members", json={"username": "alice", "team_role": "member"}
    )
    assert response.status_code == 201
    result = response.json["result"]
    assert result["user_id"] == _user_id(fab_app, "alice")
    assert result["username"] == "alice"
    assert result["team_role"] == "member"
    assert result["source"] == "manual"
    assert result["email"] == "alice@example.com"
    assert _team_membership(fab_app, "team-a", "alice") is not None


def test_add_member_sets_default_workspace_role(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "admin", "admin")
    admin = _login(fab_app, "admin", "admin")

    response = admin.post(
        f"{base}/teams/team-a/members",
        json={"username": "alice", "team_role": "member", "default_workspace_role": "editor"},
    )
    assert response.status_code == 201
    detail = client.get(f"{base}/teams/team-a").json["result"]
    assert detail["default_workspace_role"] == "editor"


def test_add_member_unknown_username_404(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    response = client.post(
        f"{base}/teams/team-a/members", json={"username": "ghost", "team_role": "member"}
    )
    assert response.status_code == 404


def test_add_member_non_admin_403(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    admin = _login(fab_app, "admin", "admin")
    response = admin.post(
        f"{base}/teams/team-a/members", json={"username": "alice", "team_role": "member"}
    )
    assert response.status_code == 403


def test_add_member_unknown_team_404(client, fab_app):
    response = client.post(
        f"{_base(fab_app)}/teams/nope/members", json={"username": "alice", "team_role": "member"}
    )
    assert response.status_code == 404


def test_add_member_duplicate_updates_role(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    client.post(f"{base}/teams/team-a/members", json={"username": "alice", "team_role": "member"})
    response = client.post(
        f"{base}/teams/team-a/members", json={"username": "alice", "team_role": "admin"}
    )
    assert response.status_code == 201
    assert response.json["result"]["team_role"] == "admin"
    assert _team_membership(fab_app, "team-a", "alice").team_role == "admin"


def test_add_member_invalid_role_400(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    response = client.post(
        f"{base}/teams/team-a/members", json={"username": "alice", "team_role": "boss"}
    )
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Remove member (team admin)
# ---------------------------------------------------------------------------


def test_remove_member_revokes_workspace_memberships(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "member")
    client.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})
    assert _workspace_membership(fab_app, "ws-a", "alice") is not None

    response = client.delete(f"{base}/teams/team-a/members/{_user_id(fab_app, 'alice')}")
    assert response.status_code == 200
    assert _team_membership(fab_app, "team-a", "alice") is None
    assert _workspace_membership(fab_app, "ws-a", "alice") is None


def test_remove_member_keeps_memberships_with_other_team(client, fab_app):
    """Documented choice: when the user belongs to other teams, workspace
    memberships are left alone (access may derive from the other team)."""
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _create_team(client, base, "team-b", "Team B")
    _join_team(fab_app, "team-a", "alice", "member")
    _join_team(fab_app, "team-b", "alice", "member")
    client.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})
    assert _workspace_membership(fab_app, "ws-a", "alice") is not None

    response = client.delete(f"{base}/teams/team-a/members/{_user_id(fab_app, 'alice')}")
    assert response.status_code == 200
    assert _team_membership(fab_app, "team-a", "alice") is None
    assert _workspace_membership(fab_app, "ws-a", "alice") is not None


def test_remove_member_unknown_404(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    response = client.delete(f"{base}/teams/team-a/members/99999")
    assert response.status_code == 404


def test_remove_member_non_admin_403(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "member")
    admin = _login(fab_app, "admin", "admin")
    response = admin.delete(f"{base}/teams/team-a/members/{_user_id(fab_app, 'alice')}")
    assert response.status_code == 403


def test_remove_member_last_admin_rejected(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "admin")

    response = client.delete(f"{base}/teams/team-a/members/{_user_id(fab_app, 'alice')}")
    assert response.status_code == 400
    assert "last team admin" in response.json["message"]
    assert _team_membership(fab_app, "team-a", "alice") is not None


def test_remove_member_ok_when_another_admin_remains(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "admin")
    _join_team(fab_app, "team-a", "bob", "admin")

    response = client.delete(f"{base}/teams/team-a/members/{_user_id(fab_app, 'alice')}")
    assert response.status_code == 200
    assert _team_membership(fab_app, "team-a", "alice") is None
    assert _team_membership(fab_app, "team-a", "bob") is not None


# ---------------------------------------------------------------------------
# Create team workspace (team admin) + baseline provisioning
# ---------------------------------------------------------------------------


def test_add_workspace_creates_with_team_and_provisions(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "member")
    _join_team(fab_app, "team-a", "bob", "member")
    _join_team(fab_app, "team-a", "admin", "admin")

    admin = _login(fab_app, "admin", "admin")
    response = admin.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})
    assert response.status_code == 201
    assert response.json["result"]["slug"] == "ws-a"

    from enterprise.workspaces.daos import TeamDAO, WorkspaceDAO

    with fab_app.app_context():
        team = TeamDAO.get_by_slug("team-a")
        workspace = WorkspaceDAO.get_by_slug("ws-a")
        assert workspace.team_id == team.id
    for username in ("admin", "alice", "bob"):
        membership = _workspace_membership(fab_app, "ws-a", username)
        assert membership is not None
        assert membership.role == "viewer"
        assert membership.source == "manual"


def test_add_workspace_uses_default_role(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    client.patch(f"{base}/teams/team-a", json={"default_workspace_role": "editor"})
    _join_team(fab_app, "team-a", "alice", "member")
    client.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})
    membership = _workspace_membership(fab_app, "ws-a", "alice")
    assert membership.role == "editor"


def test_add_workspace_uses_slug_title_default(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "member")
    response = client.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})
    assert response.status_code == 201
    assert response.json["result"]["title"] == "ws-a"


def test_add_workspace_duplicate_slug_409(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "member")
    client.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})
    response = client.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})
    assert response.status_code == 409


def test_add_workspace_non_admin_403(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    admin = _login(fab_app, "admin", "admin")
    response = admin.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})
    assert response.status_code == 403


def test_add_workspace_unknown_team_404(client, fab_app):
    response = client.post(f"{_base(fab_app)}/teams/nope/workspaces", json={"slug": "ws-a"})
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# /me includes teams
# ---------------------------------------------------------------------------


def test_me_includes_teams_for_member(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _create_team(client, base, "team-b", "Team B")
    _join_team(fab_app, "team-a", "alice", "member")

    alice = _login(fab_app, "alice", "pw")
    me = alice.get(f"{_ws_base(fab_app)}/me").json["result"]
    by_slug = {t["slug"]: t for t in me["teams"]}
    assert set(by_slug) == {"team-a"}
    assert by_slug["team-a"]["role"] == "member"


def test_me_admin_sees_all_teams(client, fab_app):
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _create_team(client, base, "team-b", "Team B")
    me = client.get(f"{_ws_base(fab_app)}/me").json["result"]
    by_slug = {t["slug"]: t for t in me["teams"]}
    assert set(by_slug) == {"team-a", "team-b"}
    assert all(t["role"] == "admin" for t in by_slug.values())


def test_me_without_teams_has_empty_list(client, fab_app):
    me = client.get(f"{_ws_base(fab_app)}/me").json["result"]
    assert me["teams"] == []


def test_me_workspaces_carry_team(client, fab_app):
    """The picker groups cards by team, so every workspace in ``/me``
    carries its owning ``team`` (or ``None`` for ungrouped workspaces)."""
    base = _base(fab_app)
    _create_team(client, base, "team-a", "Team A")
    _join_team(fab_app, "team-a", "alice", "member")
    client.post(f"{base}/teams/team-a/workspaces", json={"slug": "ws-a"})
    client.post(f"{_ws_base(fab_app)}/", json={"slug": "solo", "title": "Solo"})
    from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO

    with fab_app.app_context():
        solo = WorkspaceDAO.get_by_slug("solo")
        MembershipDAO.upsert(solo.id, _user_id(fab_app, "alice"), "viewer")

    alice = _login(fab_app, "alice", "pw")
    me = alice.get(f"{_ws_base(fab_app)}/me").json["result"]
    by_slug = {w["slug"]: w for w in me["workspaces"]}
    assert by_slug["ws-a"]["team"] == {"slug": "team-a", "title": "Team A"}
    assert by_slug["solo"]["team"] is None


# ---------------------------------------------------------------------------
# LDAP members are not baseline-provisioned (offboarding must stay possible)
# ---------------------------------------------------------------------------


class _StubLDAP:
    """Directory stub for the compound offboarding test."""

    users: list = []

    def __init__(self, settings):
        self.settings = settings

    def bind(self) -> None:
        pass

    def list_users(self):
        return list(_StubLDAP.users)

    def user_groups(self, uid: str):
        for user in _StubLDAP.users:
            if user.uid == uid:
                return list(user.member_of)
        return []

    def close(self) -> None:
        pass


def test_ldap_member_not_baselined_can_be_offboarded(client, fab_app, monkeypatch):
    """Fix 3 compound scenario: an LDAP-sourced team member is skipped by the
    API's baseline provisioning, so offboarding (groups removed) → sync
    revokes everything and deactivates the account with zero memberships."""
    from flask_appbuilder.security.sqla.models import User

    from enterprise.workspaces.daos import (
        LdapGroupMapDAO,
        MembershipDAO,
        TeamDAO,
        TeamMembershipDAO,
        WorkspaceDAO,
    )
    from enterprise.workspaces.ldap import LDAPSettings, LdapUser
    from enterprise.workspaces.models import Membership
    from enterprise.workspaces.sync import run_ldap_sync

    ORG_DN = "cn=eng,ou=groups,dc=corp,dc=com"
    EDITOR_DN = "cn=superset-editor,ou=groups,dc=corp,dc=com"
    base = _base(fab_app)
    _create_team(client, base, "eng", "Eng")
    with fab_app.app_context():
        team = TeamDAO.get_by_slug("eng")
        TeamMembershipDAO.upsert(
            team.id, _user_id(fab_app, "alice"), "member", source="ldap"
        )
    client.post(f"{base}/teams/eng/workspaces", json={"slug": "eng-prod"})

    with fab_app.app_context():
        ws = WorkspaceDAO.get_by_slug("eng-prod")
        # Baseline skipped alice: no manual row to block the deactivation gate.
        assert MembershipDAO.get(ws.id, _user_id(fab_app, "alice")) is None

    monkeypatch.setattr("enterprise.workspaces.sync.LDAPClient", _StubLDAP)
    with fab_app.app_context():
        db = fab_app.extensions["sqlalchemy"].session
        LdapGroupMapDAO.upsert(ORG_DN, team_slug="eng")
        LdapGroupMapDAO.upsert(EDITOR_DN, role="editor")

        _StubLDAP.users = [LdapUser("alice", [ORG_DN, EDITOR_DN])]
        report = run_ldap_sync(
            session=db, settings=LDAPSettings(server="ldap://fake")
        )
        # Only the workspace membership is new (the team membership is the
        # pre-seeded ldap row).
        assert report["created"] == 1, report
        db.expire_all()
        alice_id = _user_id(fab_app, "alice")
        assert (
            db.query(User).filter(User.username == "alice").one().active is True
        )
        ws_membership = MembershipDAO.get(
            WorkspaceDAO.get_by_slug("eng-prod").id, alice_id
        )
        assert ws_membership is not None
        assert ws_membership.source == "ldap"
        assert ws_membership.role == "editor"

        # Offboard: alice leaves every group; the sync must revoke both ldap
        # rows and deactivate her — no manual baseline row survives.
        _StubLDAP.users = [LdapUser("alice", [])]
        report = run_ldap_sync(
            session=db, settings=LDAPSettings(server="ldap://fake")
        )
        assert report["revoked"] == 2, report
        assert report["deactivated"] == 1, report
        db.expire_all()
        alice = db.query(User).filter(User.username == "alice").one()
        assert alice.active is False
        assert db.query(Membership).filter(Membership.user_id == alice_id).count() == 0
        from enterprise.workspaces.models import TeamMembership

        assert (
            db.query(TeamMembership)
            .filter(TeamMembership.user_id == alice_id)
            .count()
            == 0
        )
        # Hygiene: later tests expect alice to be active again.
        alice.active = True
        db.commit()
