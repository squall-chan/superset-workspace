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
End-to-end API tests through a minimal Flask-AppBuilder harness.

The harness runs a real Flask app with FAB's security manager (SQLite
file-backed) and registers :class:`WorkspacesAPI` via ``appbuilder.add_api``
— the same mechanism the host's ``@api`` decorator drives. A user with the
``can_*`` permissions on the ``Workspaces`` view menu exercises the CRUD
endpoints over HTTP.
"""

from __future__ import annotations

import pytest

from enterprise.workspaces.api.assets import WorkspaceAssetsAPI
from enterprise.workspaces.api.members import WorkspaceMembersAPI
from enterprise.workspaces.api.workspaces import WorkspacesAPI
from enterprise.workspaces.daos import set_session_factory

PERMS = ["can_get_list", "can_post", "can_get", "can_patch", "can_delete", "can_me"]
ASSET_PERMS = ["can_get_list", "can_available", "can_link", "can_unlink"]
MEMBER_PERMS = ["can_get_list", "can_post", "can_patch", "can_delete"]


def _grant(appbuilder, role, view_name, perms):
    for perm in perms:
        pv = appbuilder.sm.add_permission_view_menu(perm, view_name)
        appbuilder.sm.add_permission_role(role, pv)


@pytest.fixture(scope="module")
def fab_app(tmp_path_factory):
    from flask import Flask
    from flask_appbuilder import AppBuilder
    from flask_appbuilder.models.sqla import Base as FABBase
    from flask_appbuilder.models.sqla.base import SQLA

    db_path = tmp_path_factory.mktemp("fab") / "test.db"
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
        # Extension tables live on FAB's declarative base; create them
        # alongside the FAB security schema.
        FABBase.metadata.create_all(db.engine)

        role = appbuilder.sm.add_role("WsAdmin")
        for perm in PERMS:
            pv = appbuilder.sm.add_permission_view_menu(perm, "Workspaces")
            appbuilder.sm.add_permission_role(role, pv)
        _grant(appbuilder, role, "WorkspaceAssets", ASSET_PERMS)
        _grant(appbuilder, role, "WorkspaceMembers", MEMBER_PERMS)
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
        appbuilder.add_api(WorkspacesAPI)
        appbuilder.add_api(WorkspaceAssetsAPI)
        appbuilder.add_api(WorkspaceMembersAPI)
        set_session_factory(lambda: db.session)

    yield app
    with app.app_context():
        set_session_factory(None)


@pytest.fixture()
def client(fab_app):
    from enterprise.workspaces.models import (
        AuditLog,
        Membership,
        Team,
        Workspace,
        WorkspaceAsset,
    )

    with fab_app.app_context():
        db = fab_app.extensions["sqlalchemy"].session
        db.query(AuditLog).delete()
        db.query(WorkspaceAsset).delete()
        db.query(Membership).delete()
        db.query(Workspace).delete()
        db.query(Team).delete()
        db.commit()

    # No ``with test_client()`` here: the context-preserving form would keep
    # the request context (and its ``g.user``) alive for the whole test and
    # pollute additional test clients created later in the same test.
    c = fab_app.test_client()
    c.post(
        "/login/",
        data={"username": "admin", "password": "admin"},
        follow_redirects=True,
    )
    yield c
    c.__exit__(None, None, None)


def _base(fab_app) -> str:
    blueprint = fab_app.blueprints["WorkspacesAPI"]
    return blueprint.url_prefix


def _resources_base(fab_app) -> str:
    """Prefix of the members/assets APIs (``resource_name="workspaces"``)."""
    return fab_app.blueprints["WorkspaceMembersAPI"].url_prefix


def _admin_user_id(fab_app) -> int:
    """Id of the harness admin user (created in the module fixture)."""
    with fab_app.app_context():
        from flask_appbuilder.security.sqla.models import User

        user = fab_app.extensions["sqlalchemy"].session.query(User).filter_by(
            username="admin"
        ).one()
        return user.id


def test_api_registered_with_meta(fab_app):
    assert WorkspacesAPI._extension_api_meta["id"] == "enterprise.workspaces.api"
    assert WorkspacesAPI.class_permission_name == "Workspaces"


def test_anonymous_denied(fab_app):
    with fab_app.test_client() as anon:
        response = anon.get(f"{_base(fab_app)}/")
    assert response.status_code in (401, 403)


def test_me_anonymous_401_with_json_message(fab_app):
    """Anonymous /me returns a JSON 401, not a 500.

    FAB's ``response_401`` helper takes no kwargs — the auth-only decorator
    must use ``response(401, ...)`` instead or the TypeError surfaces as a
    server error.
    """
    with fab_app.test_client() as anon:
        response = anon.get(f"{_base(fab_app)}/me")
    assert response.status_code == 401
    assert response.json["message"] == "Authentication required"


def test_list_empty(client, fab_app):
    response = client.get(f"{_base(fab_app)}/")
    assert response.status_code == 200
    assert response.json["result"] == []


def test_create_workspace(client, fab_app):
    response = client.post(
        f"{_base(fab_app)}/",
        json={"slug": "prod-finance", "title": "Finance Production"},
    )
    assert response.status_code == 201
    result = response.json["result"]
    assert result["slug"] == "prod-finance"
    assert result["status"] == "active"
    assert result["id"] is not None


def test_create_duplicate_slug_conflict(client, fab_app):
    client.post(f"{_base(fab_app)}/", json={"slug": "dup", "title": "Dup"})
    response = client.post(f"{_base(fab_app)}/", json={"slug": "dup", "title": "Dup2"})
    assert response.status_code == 409


def test_create_grants_creator_admin_membership(client, fab_app):
    """The creator must become an admin member (console picker depends on it)."""
    from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO
    from enterprise.workspaces.models import MembershipRole

    response = client.post(
        f"{_base(fab_app)}/", json={"slug": "owned", "title": "Owned"}
    )
    assert response.status_code == 201

    with fab_app.app_context():
        workspace = WorkspaceDAO.get_by_slug("owned")
        assert workspace is not None
        admin_user_id = _admin_user_id(fab_app)
        membership = MembershipDAO.get(workspace.id, admin_user_id)
        assert membership is not None
        assert membership.role == MembershipRole.ADMIN

    me = client.get(f"{_base(fab_app)}/me").json["result"]
    assert any(w["slug"] == "owned" and w["role"] == "admin" for w in me["workspaces"])


def test_me_lists_all_workspaces_for_superuser(fab_app):
    """FAB Admin sees every workspace in the picker, role ``admin``."""
    from enterprise.workspaces.daos import WorkspaceDAO

    with fab_app.app_context():
        WorkspaceDAO.create("alpha", "Alpha")
        WorkspaceDAO.create("beta", "Beta")

    with fab_app.test_client() as root:
        root.post(
            "/login/",
            data={"username": "root", "password": "root"},
            follow_redirects=True,
        )
        me = root.get(f"{_base(fab_app)}/me").json["result"]
    assert me["is_global"] is True
    slugs = {w["slug"]: w["role"] for w in me["workspaces"]}
    assert slugs["alpha"] == "admin"
    assert slugs["beta"] == "admin"


def test_me_allows_authenticated_user_without_workspaces_permission(fab_app):
    """LDAP-provisioned users (FAB ``Public`` role, no memberships yet) must
    still be able to load the picker: ``/me`` is authentication-only. Every
    other endpoint keeps its ``Workspaces`` permission gate."""
    import uuid

    username = f"public_{uuid.uuid4().hex[:8]}"
    with fab_app.app_context():
        appbuilder = fab_app.extensions["appbuilder"]
        role = appbuilder.sm.find_role("Public")
        appbuilder.sm.add_user(
            username=username,
            first_name="Pub",
            last_name="Lic",
            email=f"{username}@example.com",
            password="public",
            role=role,
        )
    public = _login(fab_app, username, "public")

    response = public.get(f"{_base(fab_app)}/me")
    assert response.status_code == 200
    result = response.json["result"]
    assert result["is_global"] is False
    assert result["workspaces"] == []
    assert result["teams"] == []

    # Only ``/me`` was loosened; the rest of the API still 403s for this user.
    assert public.get(f"{_base(fab_app)}/").status_code == 403


def test_create_invalid_payload_400(client, fab_app):
    response = client.post(
        f"{_base(fab_app)}/", json={"slug": "Bad Slug!", "title": "X"}
    )
    assert response.status_code == 400


def test_get_by_slug(client, fab_app):
    client.post(f"{_base(fab_app)}/", json={"slug": "team-a", "title": "Team A"})
    response = client.get(f"{_base(fab_app)}/team-a")
    assert response.status_code == 200
    assert response.json["result"]["title"] == "Team A"


def test_get_missing_404(client, fab_app):
    response = client.get(f"{_base(fab_app)}/nope")
    assert response.status_code == 404


def test_patch_workspace(client, fab_app):
    client.post(f"{_base(fab_app)}/", json={"slug": "team-b", "title": "Team B"})
    response = client.patch(
        f"{_base(fab_app)}/team-b", json={"title": "Team B Renamed"}
    )
    assert response.status_code == 200
    assert response.json["result"]["title"] == "Team B Renamed"
    # Untouched fields survive (targeted PATCH, not full replacement).
    assert response.json["result"]["slug"] == "team-b"


def test_patch_hibernate_and_reactivate(client, fab_app):
    client.post(f"{_base(fab_app)}/", json={"slug": "cold", "title": "Cold"})
    assert client.patch(f"{_base(fab_app)}/cold", json={"status": "hibernated"}).json[
        "result"
    ]["status"] == "hibernated"
    assert client.patch(f"{_base(fab_app)}/cold", json={"status": "active"}).json[
        "result"
    ]["status"] == "active"


def test_patch_invalid_status_400(client, fab_app):
    client.post(f"{_base(fab_app)}/", json={"slug": "team-c", "title": "C"})
    response = client.patch(f"{_base(fab_app)}/team-c", json={"status": "archived"})
    assert response.status_code == 400


def test_patch_missing_404(client, fab_app):
    response = client.patch(f"{_base(fab_app)}/nope", json={"title": "X"})
    assert response.status_code == 404


def test_delete_workspace(client, fab_app):
    client.post(f"{_base(fab_app)}/", json={"slug": "gone", "title": "Gone"})
    response = client.delete(f"{_base(fab_app)}/gone")
    assert response.status_code == 200
    assert client.get(f"{_base(fab_app)}/gone").status_code == 404


def test_audit_trail_written(client, fab_app):
    from enterprise.workspaces.daos import AuditLogDAO

    client.post(f"{_base(fab_app)}/", json={"slug": "audited", "title": "Audited"})
    client.patch(f"{_base(fab_app)}/audited", json={"title": "Audited v2"})
    client.delete(f"{_base(fab_app)}/audited")
    with fab_app.app_context():
        actions = [log.action for log in AuditLogDAO.list()]
    assert actions == ["workspace.delete", "workspace.update", "workspace.create"]


def test_status_filter(client, fab_app):
    client.post(f"{_base(fab_app)}/", json={"slug": "hot", "title": "Hot"})
    client.post(f"{_base(fab_app)}/", json={"slug": "cold-ws", "title": "Cold"})
    client.patch(f"{_base(fab_app)}/cold-ws", json={"status": "hibernated"})
    active = client.get(f"{_base(fab_app)}/?status=active").json["result"]
    hibernated = client.get(f"{_base(fab_app)}/?status=hibernated").json["result"]
    assert {ws["slug"] for ws in active} == {"hot"}
    assert {ws["slug"] for ws in hibernated} == {"cold-ws"}


# ---------------------------------------------------------------------------
# Admin gating: mutations require membership admin, or FAB Admin superuser
# ---------------------------------------------------------------------------


def _login(fab_app, username: str, password: str):
    client = fab_app.test_client()
    client.post(
        "/login/",
        data={"username": username, "password": password},
        follow_redirects=True,
    )
    return client


def _create_editor_member(fab_app, ws_slug: str):
    """Create a WsAdmin user holding an ``editor`` membership in ``ws_slug``
    and return a logged-in test client for it."""
    import uuid

    username = f"editor_{uuid.uuid4().hex[:8]}"
    with fab_app.app_context():
        appbuilder = fab_app.extensions["appbuilder"]
        role = appbuilder.sm.find_role("WsAdmin")
        appbuilder.sm.add_user(
            username=username,
            first_name="Ed",
            last_name="Itor",
            email=f"{username}@example.com",
            password="editor",
            role=role,
        )
        user = appbuilder.sm.find_user(username=username)
        from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO

        workspace = WorkspaceDAO.get_by_slug(ws_slug)
        MembershipDAO.upsert(workspace.id, user.id, "editor")
    return _login(fab_app, username, "editor")


def test_superuser_can_patch_and_delete_workspace(fab_app, client):
    """FAB Admin without a membership row can edit and delete any workspace."""
    from enterprise.workspaces.daos import WorkspaceDAO

    with fab_app.app_context():
        WorkspaceDAO.create("editable", "Editable")

    root = _login(fab_app, "root", "root")
    response = root.patch(f"{_base(fab_app)}/editable", json={"title": "Renamed by root"})
    assert response.status_code == 200
    assert response.json["result"]["title"] == "Renamed by root"

    response = root.delete(f"{_base(fab_app)}/editable")
    assert response.status_code == 200


def test_editor_cannot_patch_or_delete_workspace(fab_app, client):
    """Membership editors can read but never administer a workspace."""
    from enterprise.workspaces.daos import WorkspaceDAO

    with fab_app.app_context():
        WorkspaceDAO.create("locked", "Locked")
    editor = _create_editor_member(fab_app, "locked")

    response = editor.patch(f"{_base(fab_app)}/locked", json={"title": "Hacked"})
    assert response.status_code == 403

    response = editor.delete(f"{_base(fab_app)}/locked")
    assert response.status_code == 403

    # Reads stay allowed for members.
    response = editor.get(f"{_base(fab_app)}/locked")
    assert response.status_code == 200


def test_editor_cannot_manage_members(fab_app, client):
    from enterprise.workspaces.daos import WorkspaceDAO

    with fab_app.app_context():
        WorkspaceDAO.create("team", "Team")
    editor = _create_editor_member(fab_app, "team")

    response = editor.post(
        f"{_resources_base(fab_app)}/members",
        json={"workspace_slug": "team", "username": "admin", "role": "viewer"},
    )
    assert response.status_code == 403


def test_superuser_can_manage_members(fab_app, client):
    from enterprise.workspaces.daos import MembershipDAO, WorkspaceDAO

    with fab_app.app_context():
        WorkspaceDAO.create("crew", "Crew")
    root = _login(fab_app, "root", "root")

    response = root.post(
        f"{_resources_base(fab_app)}/members",
        json={"workspace_slug": "crew", "username": "admin", "role": "viewer"},
    )
    assert response.status_code == 201

    with fab_app.app_context():
        workspace = WorkspaceDAO.get_by_slug("crew")
        from flask_appbuilder.security.sqla.models import User

        db = fab_app.extensions["sqlalchemy"].session
        admin_user = db.query(User).filter_by(username="admin").one()
        membership = MembershipDAO.get(workspace.id, admin_user.id)
        assert membership is not None
        assert membership.role == "viewer"


def test_superuser_can_link_assets(fab_app, client):
    from enterprise.workspaces.daos import WorkspaceDAO

    with fab_app.app_context():
        WorkspaceDAO.create("biz", "Biz")
    root = _login(fab_app, "root", "root")

    response = root.post(
        f"{_resources_base(fab_app)}/biz/assets/link",
        json={"type": "dashboard", "id": 99},
    )
    assert response.status_code == 201

    # Superuser can also list the inventory (no membership row needed).
    response = root.get(f"{_resources_base(fab_app)}/biz/assets")
    assert response.status_code == 200
    assert any(a["type"] == "dashboard" and a["id"] == 99 for a in response.json["result"])


def test_editor_cannot_link_assets(fab_app, client):
    from enterprise.workspaces.daos import WorkspaceDAO

    with fab_app.app_context():
        WorkspaceDAO.create("guarded", "Guarded")
    editor = _create_editor_member(fab_app, "guarded")

    response = editor.post(
        f"{_resources_base(fab_app)}/guarded/assets/link",
        json={"type": "dashboard", "id": 7},
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Visibility: non-admin users only see the workspaces they belong to
# ---------------------------------------------------------------------------


def test_non_admin_sees_only_membership_workspaces(fab_app, client):
    """The list endpoint returns memberships for non-admins, not everything."""
    from enterprise.workspaces.daos import WorkspaceDAO

    client.post(f"{_base(fab_app)}/", json={"slug": "mine", "title": "Mine"})
    with fab_app.app_context():
        WorkspaceDAO.create("theirs", "Theirs")

    editor = _create_editor_member(fab_app, "mine")
    response = editor.get(f"{_base(fab_app)}/")
    assert response.status_code == 200
    slugs = {ws["slug"] for ws in response.json["result"]}
    assert slugs == {"mine"}
    assert "theirs" not in slugs


def test_non_admin_without_membership_sees_nothing(fab_app, client):
    import uuid

    username = f"outsider_{uuid.uuid4().hex[:8]}"
    with fab_app.app_context():
        appbuilder = fab_app.extensions["appbuilder"]
        role = appbuilder.sm.find_role("WsAdmin")
        appbuilder.sm.add_user(
            username=username,
            first_name="Out",
            last_name="Sider",
            email=f"{username}@example.com",
            password="outsider",
            role=role,
        )
    outsider = _login(fab_app, username, "outsider")
    response = outsider.get(f"{_base(fab_app)}/")
    assert response.status_code == 200
    assert response.json["result"] == []


def test_non_admin_cannot_get_workspace_by_slug(fab_app, client):
    from enterprise.workspaces.daos import WorkspaceDAO

    client.post(f"{_base(fab_app)}/", json={"slug": "mine", "title": "Mine"})
    with fab_app.app_context():
        WorkspaceDAO.create("theirs", "Theirs")

    editor = _create_editor_member(fab_app, "mine")
    assert editor.get(f"{_base(fab_app)}/mine").status_code == 200
    response = editor.get(f"{_base(fab_app)}/theirs")
    assert response.status_code == 403


def test_superuser_lists_all_workspaces(fab_app, client):
    from enterprise.workspaces.daos import WorkspaceDAO

    client.post(f"{_base(fab_app)}/", json={"slug": "mine", "title": "Mine"})
    with fab_app.app_context():
        WorkspaceDAO.create("theirs", "Theirs")

    root = _login(fab_app, "root", "root")
    response = root.get(f"{_base(fab_app)}/")
    assert response.status_code == 200
    slugs = {ws["slug"] for ws in response.json["result"]}
    assert {"mine", "theirs"} <= slugs


def test_list_pagination_and_count(fab_app, client):
    """The list endpoint supports server-side pagination and a count."""
    from enterprise.workspaces.daos import WorkspaceDAO

    with fab_app.app_context():
        for i in range(5):
            WorkspaceDAO.create(f"ws-{i}", f"Workspace {i}")

    root = _login(fab_app, "root", "root")

    # First page: 2 rows, total 5.
    first = root.get(f"{_base(fab_app)}/?page=1&per_page=2")
    assert first.status_code == 200
    body = first.json
    assert len(body["result"]) == 2
    assert body["count"] == 5
    assert [ws["slug"] for ws in body["result"]] == ["ws-0", "ws-1"]

    # Second page continues the same ordering.
    second = root.get(f"{_base(fab_app)}/?page=2&per_page=2")
    assert [ws["slug"] for ws in second.json["result"]] == ["ws-2", "ws-3"]

    # per_page is clamped to [1, 100].
    clamped = root.get(f"{_base(fab_app)}/?per_page=1000")
    assert clamped.status_code == 200
    assert len(clamped.json["result"]) == 5
