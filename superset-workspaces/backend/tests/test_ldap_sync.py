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
LDAP sync engine tests (fake directory, no real LDAP).

Runs against the same FAB harness as the security tests: a real
Flask-AppBuilder app with SQLite and real ``ab_user``/``ab_role`` tables.
The LDAP directory is faked by swapping ``sync.LDAPClient`` for a stub.
"""

from __future__ import annotations

import logging

import pytest

from enterprise.workspaces import scoping
from enterprise.workspaces.daos import (
    AuditLogDAO,
    LdapGroupMapDAO,
    MembershipDAO,
    TeamDAO,
    TeamMembershipDAO,
    WorkspaceDAO,
    set_session_factory,
)
from enterprise.workspaces.ldap import LDAPError, LDAPSettings, LdapUser
from enterprise.workspaces.models import (
    AuditLog,
    LdapGroupMap,
    Membership,
    Team,
    TeamMembership,
    Workspace,
    WorkspaceAsset,
)
from enterprise.workspaces.security import ROLE_PREFIX, is_derived_role, resolve_user_id
from enterprise.workspaces.sync import (
    desired_memberships,
    run_ldap_sync,
    superset_role,
    sync_user_on_login,
)

ORG_DN = "cn=eng,ou=groups,dc=corp,dc=com"
VIEWER_DN = "cn=superset-viewer,ou=groups,dc=corp,dc=com"
EDITOR_DN = "cn=superset-editor,ou=groups,dc=corp,dc=com"
ADMIN_DN = "cn=superset-ws-admin,ou=groups,dc=corp,dc=com"
UNKNOWN_DN = "cn=other,ou=groups,dc=corp,dc=com"


class FakeLDAPClient:
    """Stub directory client: swap ``sync.LDAPClient`` for this."""

    users: list[LdapUser] = []
    bind_error: str | None = None

    def __init__(self, settings: LDAPSettings):
        self.settings = settings
        self.bound = False

    def bind(self) -> None:
        if FakeLDAPClient.bind_error:
            raise LDAPError(f"LDAP bind failed: {FakeLDAPClient.bind_error}")
        self.bound = True

    def list_users(self) -> list[LdapUser]:
        return list(FakeLDAPClient.users)

    def user_groups(self, uid: str) -> list[str]:
        for user in FakeLDAPClient.users:
            if user.uid == uid:
                return list(user.member_of)
        return []

    def close(self) -> None:
        self.bound = False


@pytest.fixture(scope="module")
def fab_app(tmp_path_factory):
    from flask import Flask
    from flask_appbuilder import AppBuilder
    from flask_appbuilder.models.sqla import Base as FABBase
    from flask_appbuilder.models.sqla.base import SQLA

    db_path = tmp_path_factory.mktemp("fab") / "ldap_sync.db"
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY="test-secret",
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{db_path}",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        WTF_CSRF_ENABLED=False,
        AUTH_LDAP_SERVER="ldap://fake",
        AUTH_LDAP_SEARCH="ou=people,dc=corp,dc=com",
    )
    db = SQLA(app)
    with app.app_context():
        appbuilder = AppBuilder(app, db.session)
        FABBase.metadata.create_all(db.engine)

        gamma = appbuilder.sm.find_role("Gamma") or appbuilder.sm.add_role("Gamma")
        for username, email in (
            ("alice", "alice@example.com"),
            ("bob", "bob@example.com"),
            ("carol", "carol@example.com"),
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
    """Wipe extension tables, derived roles and seeded permission rows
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
        for user in db.query(User).filter(
            User.username.in_(["alice", "bob", "carol"])
        ):
            user.roles = [r for r in user.roles if not is_derived_role(r.name)]
            user.active = True
        for role in db.query(Role).filter(Role.name.like(f"{ROLE_PREFIX}%")):
            db.delete(role)
        db.query(AuditLog).delete()
        db.query(WorkspaceAsset).delete()
        db.query(Membership).delete()
        db.query(TeamMembership).delete()
        db.query(LdapGroupMap).delete()
        db.query(Workspace).delete()
        db.query(Team).delete()
        db.query(PermissionView).delete()
        db.query(Permission).delete()
        db.query(ViewMenu).delete()
        db.commit()
        yield


def _session(fab_app):
    return fab_app.extensions["sqlalchemy"].session


def _seed() -> Team:
    """Team eng, workspace eng-prod and the v2 mapping rows."""
    team = TeamDAO.create("eng", "Engineering")
    WorkspaceDAO.create("eng-prod", "Eng Prod", team_id=team.id)
    LdapGroupMapDAO.upsert(ORG_DN, team_slug="eng")
    LdapGroupMapDAO.upsert(VIEWER_DN, role="viewer")
    LdapGroupMapDAO.upsert(EDITOR_DN, role="editor")
    LdapGroupMapDAO.upsert(ADMIN_DN, role="admin")
    return team


def _row(group_dn, *, team_slug=None, workspace_slug=None, role=None) -> LdapGroupMap:
    return LdapGroupMap(
        group_dn=group_dn,
        team_slug=team_slug,
        workspace_slug=workspace_slug,
        role=role,
    )


def _run(monkeypatch, session, users, *, dry_run: bool = False) -> dict:
    monkeypatch.setattr("enterprise.workspaces.sync.LDAPClient", FakeLDAPClient)
    FakeLDAPClient.users = users
    FakeLDAPClient.bind_error = None
    return run_ldap_sync(
        session=session,
        dry_run=dry_run,
        settings=LDAPSettings(server="ldap://fake"),
    )


def _roles(fab_app, username: str) -> set[str]:
    from flask_appbuilder.security.sqla.models import User

    db = _session(fab_app)
    db.expire_all()
    user = db.query(User).filter(User.username == username).one()
    return {r.name for r in user.roles}


def _audit_actions(fab_app) -> list[str]:
    db = _session(fab_app)
    db.expire_all()
    return [entry.action for entry in db.query(AuditLog).order_by(AuditLog.id).all()]


# ---------------------------------------------------------------------------
# superset_role (v2 gate + fixed vocabulary)
# ---------------------------------------------------------------------------


def test_superset_role_none_when_no_vocabulary_row_held():
    rows = [_row(ORG_DN, team_slug="eng")]
    assert superset_role({ORG_DN}, rows) is None
    assert superset_role(set(), rows) is None


def test_superset_role_ignores_team_and_workspace_rows():
    rows = [
        _row("cn=role,ou=g,dc=x", team_slug="eng", role="viewer"),
        _row("cn=ws,ou=g,dc=x", workspace_slug="eng-prod", role="admin"),
    ]
    assert superset_role({"cn=role,ou=g,dc=x", "cn=ws,ou=g,dc=x"}, rows) is None


def test_superset_role_highest_held_vocabulary_row_wins():
    """Holding several superset groups resolves by rank (viewer < editor <
    admin), not by row order / DN sort."""
    rows = [
        _row("cn=superset-viewer,ou=g,dc=x", role="viewer"),
        _row("cn=superset-editor,ou=g,dc=x", role="editor"),
        _row("cn=superset-ws-admin,ou=g,dc=x", role="admin"),
    ]
    held = {r.group_dn for r in rows}
    assert superset_role(held, rows) == "admin"
    assert superset_role(held, list(reversed(rows))) == "admin"
    assert superset_role({"cn=superset-viewer,ou=g,dc=x"}, rows) == "viewer"
    assert superset_role({"cn=superset-editor,ou=g,dc=x"}, rows) == "editor"


# ---------------------------------------------------------------------------
# desired_memberships
# ---------------------------------------------------------------------------


def _teams():
    return {t.slug: t for t in TeamDAO.list()}


def test_desired_memberships_department_only_is_denied(fab_app, clean):
    """Gate: org-group membership alone grants nothing."""
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired == {"team_memberships": {}, "workspace_memberships": {}}


def test_desired_memberships_superset_group_only_is_denied(fab_app, clean):
    """Gate: superset group without a department has nothing to scope over."""
    _seed()
    user = LdapUser(uid="alice", member_of=[EDITOR_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired == {"team_memberships": {}, "workspace_memberships": {}}


def test_desired_memberships_org_plus_viewer(fab_app, clean):
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN, VIEWER_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired == {
        "team_memberships": {"eng": "member"},
        "workspace_memberships": {"eng-prod": "viewer"},
    }


def test_desired_memberships_org_plus_editor(fab_app, clean):
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN, EDITOR_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired["team_memberships"] == {"eng": "member"}
    assert desired["workspace_memberships"] == {"eng-prod": "editor"}


def test_desired_memberships_admin_group_grants_team_and_workspace_admin(
    fab_app, clean
):
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN, ADMIN_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired["team_memberships"] == {"eng": "admin"}
    assert desired["workspace_memberships"] == {"eng-prod": "admin"}


def test_desired_memberships_highest_held_vocabulary_group_wins(fab_app, clean):
    _seed()
    user = LdapUser(uid="alice", member_of=[ORG_DN, VIEWER_DN, ADMIN_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired["team_memberships"] == {"eng": "admin"}
    assert desired["workspace_memberships"] == {"eng-prod": "admin"}


def test_desired_memberships_unmapped_groups_ignored(fab_app, clean):
    _seed()
    user = LdapUser(uid="alice", member_of=[UNKNOWN_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired == {"team_memberships": {}, "workspace_memberships": {}}


def test_desired_memberships_multi_department_applies_role_to_all(fab_app, clean):
    _seed()
    data_dn = "cn=data,ou=groups,dc=corp,dc=com"
    team2 = TeamDAO.create("data", "Data")
    WorkspaceDAO.create("data-lake", "Data Lake", team_id=team2.id)
    LdapGroupMapDAO.upsert(data_dn, team_slug="data")
    user = LdapUser(uid="alice", member_of=[ORG_DN, data_dn, EDITOR_DN])
    desired = desired_memberships(
        user, rows=LdapGroupMapDAO.list_all(), teams=_teams()
    )
    assert desired["team_memberships"] == {"eng": "member", "data": "member"}
    assert desired["workspace_memberships"] == {
        "eng-prod": "editor",
        "data-lake": "editor",
    }


# ---------------------------------------------------------------------------
# run_ldap_sync: reconcile loop
# ---------------------------------------------------------------------------


def test_run_ldap_sync_onboards_user(fab_app, clean, monkeypatch):
    _seed()
    report = _run(
        monkeypatch, _session(fab_app), [LdapUser("alice", [ORG_DN, EDITOR_DN])]
    )
    assert report == {
        "users_seen": 1,
        "created": 2,
        "updated": 0,
        "revoked": 0,
        "deactivated": 0,
        "user_missing": 0,
        "errors": [],
    }

    db = _session(fab_app)
    db.expire_all()
    alice_id = resolve_user_id("alice")
    tm = (
        db.query(TeamMembership)
        .filter(TeamMembership.user_id == alice_id)
        .one()
    )
    assert tm.team_role == "member" and tm.source == "ldap"
    m = db.query(Membership).filter(Membership.user_id == alice_id).one()
    assert m.role == "editor" and m.source == "ldap"
    # Derived role was synced from the membership rows.
    roles = _roles(fab_app, "alice")
    assert "[WS:eng-prod]:editor" in roles
    # Audit trail.
    actions = _audit_actions(fab_app)
    assert "team_membership.created" in actions
    assert "membership.created" in actions
    for entry in db.query(AuditLog).all():
        assert entry.entity_type == "ldap_sync"

    # Second run is a no-op.
    report2 = _run(
        monkeypatch, _session(fab_app), [LdapUser("alice", [ORG_DN, EDITOR_DN])]
    )
    assert report2["created"] == 0 and report2["updated"] == 0
    assert _audit_actions(fab_app) == actions


def test_run_ldap_sync_updates_changed_roles(fab_app, clean, monkeypatch):
    _seed()
    _run(monkeypatch, _session(fab_app), [LdapUser("alice", [ORG_DN, EDITOR_DN])])
    report = _run(monkeypatch, _session(fab_app), [LdapUser("alice", [ORG_DN, ADMIN_DN])])
    assert report["updated"] == 2

    db = _session(fab_app)
    db.expire_all()
    alice_id = resolve_user_id("alice")
    tm = (
        db.query(TeamMembership)
        .filter(TeamMembership.user_id == alice_id)
        .one()
    )
    assert tm.team_role == "admin"
    m = db.query(Membership).filter(Membership.user_id == alice_id).one()
    assert m.role == "admin"
    roles = _roles(fab_app, "alice")
    assert "[WS:eng-prod]:admin" in roles
    assert "[WS:eng-prod]:editor" not in roles
    actions = _audit_actions(fab_app)
    assert "team_membership.updated" in actions
    assert "membership.updated" in actions


def test_run_ldap_sync_revokes_stale_ldap_rows_only(fab_app, clean, monkeypatch):
    team = _seed()
    ws2 = WorkspaceDAO.create("eng-archive", "Eng Archive", team_id=team.id)
    alice_id = resolve_user_id("alice")
    MembershipDAO.upsert(ws2.id, alice_id, "viewer", source="manual")
    _run(
        monkeypatch, _session(fab_app), [LdapUser("alice", [ORG_DN, EDITOR_DN])]
    )

    # Alice loses the superset group but stays in the org: the LDAP rows are
    # revoked, the manual eng-archive row survives and prevents deactivation.
    report = _run(monkeypatch, _session(fab_app), [LdapUser("alice", [ORG_DN])])
    assert report["revoked"] == 2
    assert report["deactivated"] == 0

    db = _session(fab_app)
    db.expire_all()
    eng_prod = WorkspaceDAO.get_by_slug("eng-prod")
    assert MembershipDAO.get(eng_prod.id, alice_id) is None
    assert db.query(TeamMembership).count() == 0
    # Manual memberships are never touched by the sync.
    assert MembershipDAO.get(ws2.id, alice_id) is not None
    actions = _audit_actions(fab_app)
    assert "membership.revoked" in actions
    assert "team_membership.revoked" in actions


def test_run_ldap_sync_does_not_deactivate_plain_fab_user(fab_app, clean, monkeypatch):
    """A FAB account that was never LDAP-provisioned (no memberships at all)
    must not be deactivated by a full run, even though the directory knows
    its uid."""
    from flask_appbuilder.security.sqla.models import User

    _seed()
    db = _session(fab_app)
    assert db.query(User).filter(User.username == "alice").one().active is True

    report = _run(monkeypatch, db, [LdapUser("alice", [ORG_DN])])
    assert report["deactivated"] == 0

    db.expire_all()
    assert db.query(User).filter(User.username == "alice").one().active is True
    assert "user.deactivated" not in _audit_actions(fab_app)


def test_run_ldap_sync_deactivates_user_with_revoked_ldap_memberships(
    fab_app, clean, monkeypatch
):
    """Deactivation only fires for a user whose LDAP memberships were revoked
    in this run and who now has zero memberships remaining."""
    from flask_appbuilder.security.sqla.models import User

    _seed()
    db = _session(fab_app)
    _run(monkeypatch, db, [LdapUser("alice", [ORG_DN, EDITOR_DN])])
    assert db.query(User).filter(User.username == "alice").one().active is True

    report = _run(monkeypatch, db, [LdapUser("alice", [ORG_DN])])
    assert report["revoked"] == 2
    assert report["deactivated"] == 1

    db.expire_all()
    assert db.query(User).filter(User.username == "alice").one().active is False
    assert "user.deactivated" in _audit_actions(fab_app)


def test_run_ldap_sync_keeps_user_with_manual_membership_active(
    fab_app, clean, monkeypatch
):
    from flask_appbuilder.security.sqla.models import User

    team = _seed()
    ws = WorkspaceDAO.get_by_slug("eng-prod")
    MembershipDAO.upsert(ws.id, resolve_user_id("alice"), "viewer", source="manual")

    report = _run(monkeypatch, _session(fab_app), [LdapUser("alice", [ORG_DN])])
    assert report["deactivated"] == 0
    db = _session(fab_app)
    db.expire_all()
    assert db.query(User).filter(User.username == "alice").one().active is True


def test_run_ldap_sync_ignores_unmapped_group_dns(fab_app, clean, monkeypatch):
    _seed()
    report = _run(
        monkeypatch,
        _session(fab_app),
        [LdapUser("alice", [UNKNOWN_DN, ORG_DN, EDITOR_DN])],
    )
    assert report["created"] == 2
    assert report["errors"] == []


def test_run_ldap_sync_skips_missing_fab_user(fab_app, clean, monkeypatch):
    _seed()
    report = _run(monkeypatch, _session(fab_app), [LdapUser("ghost", [ORG_DN, EDITOR_DN])])
    assert report["user_missing"] == 1
    assert any("ghost" in err for err in report["errors"])
    db = _session(fab_app)
    db.expire_all()
    assert db.query(TeamMembership).count() == 0
    assert db.query(Membership).count() == 0


def test_run_ldap_sync_dry_run_plans_without_writing(fab_app, clean, monkeypatch):
    from flask_appbuilder.security.sqla.models import User

    _seed()
    db = _session(fab_app)
    report = _run(
        monkeypatch, db, [LdapUser("alice", [ORG_DN, EDITOR_DN])], dry_run=True
    )
    assert report["users_seen"] == 1
    assert report["created"] == 2

    db.expire_all()
    assert db.query(TeamMembership).count() == 0
    assert db.query(Membership).count() == 0
    assert db.query(AuditLog).count() == 0
    fab_user = db.query(User).filter(User.username == "alice").one()
    assert not any(is_derived_role(r.name) for r in fab_user.roles)
    assert fab_user.active is True


def test_run_ldap_sync_reports_ldap_failure(fab_app, clean, monkeypatch):
    monkeypatch.setattr("enterprise.workspaces.sync.LDAPClient", FakeLDAPClient)
    FakeLDAPClient.users = []
    FakeLDAPClient.bind_error = "connection refused"
    report = run_ldap_sync(
        session=_session(fab_app), settings=LDAPSettings(server="ldap://fake")
    )
    assert report["users_seen"] == 0
    assert any("connection refused" in err for err in report["errors"])


def test_run_ldap_sync_denies_department_only_user(fab_app, clean, monkeypatch):
    """A user in the org group but no superset group is not provisioned."""
    from flask_appbuilder.security.sqla.models import User

    _seed()
    db = _session(fab_app)
    report = _run(monkeypatch, db, [LdapUser("alice", [ORG_DN])])
    assert report["created"] == 0 and report["revoked"] == 0
    db.expire_all()
    assert db.query(TeamMembership).count() == 0
    assert db.query(Membership).count() == 0
    assert not any(
        is_derived_role(r.name)
        for r in db.query(User).filter(User.username == "alice").one().roles
    )


# ---------------------------------------------------------------------------
# LDAPSettings.from_config
# ---------------------------------------------------------------------------


def test_ldap_settings_from_config_maps_flask_keys():
    settings = LDAPSettings.from_config(
        {
            "AUTH_LDAP_SERVER": "ldap://dir.example.com",
            "AUTH_LDAP_USERNAME_FORMAT": "uid=%s,ou=people,dc=example,dc=com",
            "AUTH_LDAP_SEARCH": "ou=people,dc=example,dc=com",
            "AUTH_LDAP_UID_FIELD": "sAMAccountName",
            "AUTH_LDAP_BIND_USER": "cn=svc",
            "AUTH_LDAP_BIND_PASSWORD": "secret",
            "AUTH_LDAP_USE_TLS": True,
        }
    )
    assert settings.server == "ldap://dir.example.com"
    assert settings.username_format == "uid=%s,ou=people,dc=example,dc=com"
    assert settings.search_base == "ou=people,dc=example,dc=com"
    assert settings.uid_field == "sAMAccountName"
    assert settings.bind_user == "cn=svc"
    assert settings.bind_password == "secret"
    assert settings.use_tls is True


def test_ldap_settings_from_config_defaults():
    settings = LDAPSettings.from_config({"AUTH_LDAP_SERVER": "ldap://x"})
    assert settings.uid_field == "uid"
    assert settings.use_tls is False
    assert settings.search_base is None


def test_ldap_settings_from_config_requires_server():
    with pytest.raises(LDAPError):
        LDAPSettings.from_config({"AUTH_LDAP_SEARCH": "ou=people,dc=x"})


# ---------------------------------------------------------------------------
# sync_user_on_login (single-user engine)
# ---------------------------------------------------------------------------


def test_sync_user_on_login_syncs_one_user(fab_app, clean, monkeypatch):
    _seed()
    monkeypatch.setattr("enterprise.workspaces.sync.LDAPClient", FakeLDAPClient)
    FakeLDAPClient.users = [LdapUser("alice", [ORG_DN, EDITOR_DN])]
    FakeLDAPClient.bind_error = None

    report = sync_user_on_login("alice", session=_session(fab_app))
    assert report["created"] == 2
    db = _session(fab_app)
    db.expire_all()
    assert db.query(Membership).filter(Membership.user_id == resolve_user_id("alice")).count() == 1


def test_sync_user_on_login_returns_error_on_failure(fab_app, clean, monkeypatch):
    # Directory failure -> {"error": ...}; never raises out of the hook.
    monkeypatch.setattr("enterprise.workspaces.sync.LDAPClient", FakeLDAPClient)
    FakeLDAPClient.users = []
    FakeLDAPClient.bind_error = "connection refused"
    report = sync_user_on_login("alice", session=_session(fab_app))
    assert "error" in report
    assert "connection refused" in report["error"]


def test_sync_user_on_login_logs_warning_on_failure(fab_app, clean, monkeypatch, caplog):
    monkeypatch.setattr("enterprise.workspaces.sync.LDAPClient", FakeLDAPClient)
    FakeLDAPClient.users = []
    FakeLDAPClient.bind_error = "connection refused"

    with caplog.at_level(logging.WARNING, logger="enterprise.workspaces.sync"):
        report = sync_user_on_login("alice", session=_session(fab_app))

    assert "error" in report
    assert any(
        rec.levelno == logging.WARNING
        and "alice" in rec.getMessage()
        and "connection refused" in rec.getMessage()
        for rec in caplog.records
    )


# ---------------------------------------------------------------------------
# Login hook (auth_user_ldap wrapper)
# ---------------------------------------------------------------------------


def test_install_login_sync_wraps_and_is_idempotent():
    import flask_appbuilder.security.manager as sm_module

    before = sm_module.BaseSecurityManager.auth_user_ldap
    try:
        assert scoping.install_login_sync() is True
        installed = sm_module.BaseSecurityManager.auth_user_ldap
        assert getattr(installed, "__wrapped__", None) is not None
        assert scoping.install_login_sync() is True
        assert sm_module.BaseSecurityManager.auth_user_ldap is installed
    finally:
        sm_module.BaseSecurityManager.auth_user_ldap = before


def test_login_sync_wrapper_calls_sync_after_successful_auth(monkeypatch):
    calls = []

    class FakeUser:
        username = "alice"

    class FakeSM:
        session = None

    def original(self, username, password):
        return FakeUser()

    wrapped = scoping._wrap_auth_user_ldap(original)
    monkeypatch.setattr(
        scoping, "sync_user_on_login", lambda uid, session: calls.append(uid)
    )
    result = wrapped(FakeSM(), "alice", "pw")
    assert result.username == "alice"
    assert calls == ["alice"]


def test_login_sync_wrapper_skips_failed_auth(monkeypatch):
    calls = []

    class FakeSM:
        session = None

    def original(self, username, password):
        return None

    wrapped = scoping._wrap_auth_user_ldap(original)
    monkeypatch.setattr(
        scoping, "sync_user_on_login", lambda uid, session: calls.append(uid)
    )
    assert wrapped(FakeSM(), "alice", "bad") is None
    assert calls == []


def test_login_sync_wrapper_never_breaks_auth(monkeypatch):
    class FakeUser:
        username = "bob"

    class FakeSM:
        session = None

    def original(self, username, password):
        return FakeUser()

    def boom(uid, session):
        raise RuntimeError("ldap sync exploded")

    wrapped = scoping._wrap_auth_user_ldap(original)
    monkeypatch.setattr(scoping, "sync_user_on_login", boom)
    result = wrapped(FakeSM(), "bob", "pw")
    assert result is not None and result.username == "bob"
