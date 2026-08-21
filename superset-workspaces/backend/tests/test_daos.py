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

"""DAO-level tests: CRUD, membership upsert semantics, audit writes."""

from __future__ import annotations

import pytest

from enterprise.workspaces.daos import (
    AuditLogDAO,
    LdapGroupMapDAO,
    MembershipDAO,
    TeamDAO,
    TeamMembershipDAO,
    WorkspaceDAO,
)
from enterprise.workspaces.models import MembershipRole, TeamRole, WorkspaceStatus


def test_workspace_crud_roundtrip(session):
    ws = WorkspaceDAO.create(
        slug="prod-finance",
        title="Finance Production",
        description="Quarterly reporting",
    )
    assert ws.id is not None
    assert ws.status == WorkspaceStatus.ACTIVE

    fetched = WorkspaceDAO.get_by_slug("prod-finance")
    assert fetched is not None and fetched.title == "Finance Production"
    assert WorkspaceDAO.get_by_slug("nope") is None

    updated = WorkspaceDAO.update(
        ws, title="Finance Prod", status=WorkspaceStatus.HIBERNATED
    )
    assert updated.title == "Finance Prod"
    assert updated.status == WorkspaceStatus.HIBERNATED
    assert WorkspaceDAO.get_by_slug("prod-finance").status == WorkspaceStatus.HIBERNATED

    assert [w.slug for w in WorkspaceDAO.list()] == ["prod-finance"]
    assert WorkspaceDAO.list(status=WorkspaceStatus.ACTIVE) == []
    assert [w.slug for w in WorkspaceDAO.list(status=WorkspaceStatus.HIBERNATED)] == [
        "prod-finance"
    ]

    WorkspaceDAO.delete(fetched)
    assert WorkspaceDAO.get_by_slug("prod-finance") is None


def test_workspace_list_pagination(session):
    for i in range(5):
        WorkspaceDAO.create(slug=f"ws-{i}", title=f"Workspace {i}")
    assert [w.slug for w in WorkspaceDAO.list(page=1, per_page=2)] == ["ws-0", "ws-1"]
    assert [w.slug for w in WorkspaceDAO.list(page=3, per_page=2)] == ["ws-4"]


def test_membership_upsert_creates_then_updates(session):
    ws = WorkspaceDAO.create(slug="team-a", title="Team A")
    membership, created = MembershipDAO.upsert(
        ws.id, user_id=10, role=MembershipRole.VIEWER
    )
    assert created is True
    assert MembershipDAO.get(ws.id, 10).role == MembershipRole.VIEWER

    membership, created = MembershipDAO.upsert(
        ws.id, user_id=10, role=MembershipRole.ADMIN
    )
    assert created is False
    assert membership.role == MembershipRole.ADMIN

    # Same role is a no-op.
    membership, created = MembershipDAO.upsert(
        ws.id, user_id=10, role=MembershipRole.ADMIN
    )
    assert created is False
    assert membership.role == MembershipRole.ADMIN


def test_membership_delete(session):
    ws = WorkspaceDAO.create(slug="team-b", title="Team B")
    MembershipDAO.upsert(ws.id, user_id=11, role=MembershipRole.EDITOR)
    assert MembershipDAO.delete(ws.id, 11) is True
    assert MembershipDAO.delete(ws.id, 11) is False
    assert MembershipDAO.get(ws.id, 11) is None


def test_membership_listing(session):
    ws_a = WorkspaceDAO.create(slug="team-c", title="Team C")
    ws_b = WorkspaceDAO.create(slug="team-d", title="Team D")
    for user_id in (1, 2, 3):
        MembershipDAO.upsert(ws_a.id, user_id, MembershipRole.VIEWER)
    MembershipDAO.upsert(ws_b.id, 1, MembershipRole.ADMIN)

    assert [m.user_id for m in MembershipDAO.list_for_workspace(ws_a.id)] == [1, 2, 3]
    assert [
        (m.workspace_id, m.role) for m in MembershipDAO.list_for_user(1)
    ] == [(ws_a.id, MembershipRole.VIEWER), (ws_b.id, MembershipRole.ADMIN)]


def test_audit_log_crud(session):
    entry = AuditLogDAO.record(
        "workspace.create",
        actor_user_id=1,
        workspace_slug="audit-me",
        entity_type="workspace",
        entity_id=1,
        after={"slug": "audit-me"},
    )
    assert entry.id is not None
    rows = AuditLogDAO.list(workspace_slug="audit-me")
    assert len(rows) == 1
    assert rows[0].action == "workspace.create"
    assert AuditLogDAO.list(action="workspace.delete") == []


def test_audit_log_ordering_and_pagination(session):
    for i in range(3):
        AuditLogDAO.record("workspace.create", workspace_slug="w", entity_id=i)
    rows = AuditLogDAO.list(page=1, per_page=2)
    assert len(rows) == 2
    # Most recent first.
    assert rows[0].entity_id == 2
    assert rows[1].entity_id == 1


def test_team_dao_crud_roundtrip(session):
    team = TeamDAO.create(
        slug="data-platform",
        title="Data Platform",
        description="Core analytics",
        default_workspace_role=MembershipRole.ADMIN,
    )
    assert team.id is not None
    assert team.retire_policy == "detach"
    assert team.default_workspace_role == MembershipRole.ADMIN

    fetched = TeamDAO.get_by_slug("data-platform")
    assert fetched is not None and fetched.title == "Data Platform"
    assert TeamDAO.get_by_slug("nope") is None

    updated = TeamDAO.update(
        fetched,
        title="Data Platform 2",
        description="Updated description",
        default_workspace_role=MembershipRole.VIEWER,
        retire_policy="keep",
    )
    assert updated.title == "Data Platform 2"
    assert updated.description == "Updated description"
    assert updated.default_workspace_role == MembershipRole.VIEWER
    assert updated.retire_policy == "keep"
    assert TeamDAO.get_by_slug("data-platform").title == "Data Platform 2"

    # None args are no-ops.
    TeamDAO.update(fetched, title=None, default_workspace_role=None)
    assert fetched.title == "Data Platform 2"
    assert fetched.default_workspace_role == MembershipRole.VIEWER

    assert [t.slug for t in TeamDAO.list()] == ["data-platform"]

    TeamDAO.delete(fetched)
    assert TeamDAO.get_by_slug("data-platform") is None


def test_team_dao_update_clear_sets_fields_none(session):
    team = TeamDAO.create(
        slug="clear-me",
        title="T",
        description="D",
        default_workspace_role="editor",
    )
    TeamDAO.update(team, clear={"description", "default_workspace_role"})
    assert team.description is None
    assert team.default_workspace_role is None
    assert team.title == "T"

    with pytest.raises(ValueError, match="no field"):
        TeamDAO.update(team, clear={"not_a_field"})

    # ``None`` args stay no-ops even with clear in play.
    TeamDAO.update(team, title=None, default_workspace_role="viewer")
    assert team.default_workspace_role == "viewer"
    assert team.title == "T"


def test_team_dao_list_pagination(session):
    for i in range(3):
        TeamDAO.create(slug=f"team-{i}", title=f"Team {i}")
    assert [t.slug for t in TeamDAO.list(page=2, per_page=2)] == ["team-2"]


def test_team_membership_dao_upsert_and_list(session):
    team = TeamDAO.create(slug="eng", title="Engineering")
    membership, created = TeamMembershipDAO.upsert(
        team.id, user_id=1, team_role=TeamRole.ADMIN
    )
    assert created is True
    assert membership.source == "manual"
    assert TeamMembershipDAO.get(team.id, 1).team_role == TeamRole.ADMIN

    membership, created = TeamMembershipDAO.upsert(
        team.id, user_id=1, team_role=TeamRole.MEMBER
    )
    assert created is False
    assert membership.team_role == TeamRole.MEMBER

    # Same role is a no-op.
    membership, created = TeamMembershipDAO.upsert(
        team.id, user_id=1, team_role=TeamRole.MEMBER
    )
    assert created is False
    assert membership.team_role == TeamRole.MEMBER

    TeamMembershipDAO.upsert(team.id, user_id=2, team_role=TeamRole.MEMBER, source="ldap")
    assert [m.user_id for m in TeamMembershipDAO.list_for_team(team.id)] == [1, 2]
    assert [m.team_id for m in TeamMembershipDAO.list_for_user(1)] == [team.id]
    assert TeamMembershipDAO.count(team.id) == 2

    assert TeamMembershipDAO.delete(team.id, 1) is True
    assert TeamMembershipDAO.delete(team.id, 1) is False
    assert TeamMembershipDAO.get(team.id, 1) is None
    assert TeamMembershipDAO.count(team.id) == 1


def test_team_membership_dao_upsert_source(session):
    team = TeamDAO.create(slug="src-team", title="Src")
    membership, created = TeamMembershipDAO.upsert(
        team.id, user_id=42, team_role=TeamRole.MEMBER, source="ldap"
    )
    assert created is True
    assert membership.source == "ldap"

    membership, created = TeamMembershipDAO.upsert(
        team.id, user_id=42, team_role=TeamRole.ADMIN, source="manual"
    )
    assert created is False
    assert membership.team_role == TeamRole.ADMIN
    assert membership.source == "manual"


def test_ldap_group_map_dao_upsert_and_validation(session):
    dn = "cn=eng,ou=groups,dc=example,dc=com"
    mapping, created = LdapGroupMapDAO.upsert(dn, team_slug="eng")
    assert created is True
    assert mapping.team_slug == "eng"
    assert mapping.workspace_slug is None
    assert mapping.role is None

    # Update path moves the mapping to a workspace (role required).
    mapping, created = LdapGroupMapDAO.upsert(dn, workspace_slug="eng-ws", role="viewer")
    assert created is False
    assert mapping.workspace_slug == "eng-ws"
    assert mapping.team_slug is None
    assert mapping.role == "viewer"

    # Exactly one of team_slug/workspace_slug must be set.
    with pytest.raises(ValueError, match="exactly one"):
        LdapGroupMapDAO.upsert("cn=none,ou=groups,dc=example,dc=com")
    with pytest.raises(ValueError, match="exactly one"):
        LdapGroupMapDAO.upsert(
            "cn=both,ou=groups,dc=example,dc=com",
            team_slug="a",
            workspace_slug="b",
        )
    # Role is required when workspace_slug is set.
    with pytest.raises(ValueError, match="role"):
        LdapGroupMapDAO.upsert("cn=ws-no-role,ou=groups,dc=example,dc=com", workspace_slug="b")

    assert {m.group_dn for m in LdapGroupMapDAO.list_all()} == {dn}

    assert LdapGroupMapDAO.get(dn).team_slug is None
    LdapGroupMapDAO.upsert("cn=other,ou=groups,dc=example,dc=com", team_slug="other")

    LdapGroupMapDAO.delete_missing({dn})
    assert {m.group_dn for m in LdapGroupMapDAO.list_all()} == {dn}

    assert LdapGroupMapDAO.delete(dn) is True
    assert LdapGroupMapDAO.delete(dn) is False

    LdapGroupMapDAO.delete_missing(set())
    assert LdapGroupMapDAO.list_all() == []


def test_ldap_group_map_upsert_global_superset_row(session):
    dn = "cn=superset-editor,ou=groups,dc=example,dc=com"
    mapping, created = LdapGroupMapDAO.upsert(dn, role="editor")
    assert created is True
    assert mapping.team_slug is None
    assert mapping.workspace_slug is None
    assert mapping.role == "editor"

    # Update clears team/workspace when moving an org row to global form.
    mapping2, created2 = LdapGroupMapDAO.upsert(dn, role="editor")
    assert created2 is False and mapping2.role == "editor"


def test_ldap_group_map_upsert_requires_role_for_global_row(session):
    with pytest.raises(ValueError, match="global superset"):
        LdapGroupMapDAO.upsert("cn=neither,ou=groups,dc=example,dc=com")


def test_ldap_group_map_upsert_rejects_invalid_role(session):
    with pytest.raises(ValueError, match="invalid LdapGroupMap role"):
        LdapGroupMapDAO.upsert(
            "cn=superset-bogus,ou=groups,dc=example,dc=com", role="bogus"
        )
    with pytest.raises(ValueError, match="invalid LdapGroupMap role"):
        LdapGroupMapDAO.upsert(
            "cn=superset-empty,ou=groups,dc=example,dc=com", role=""
        )
    assert LdapGroupMapDAO.get("cn=superset-bogus,ou=groups,dc=example,dc=com") is None


def test_membership_dao_upsert_source(session):
    ws = WorkspaceDAO.create(slug="src-ws", title="Src")
    membership, created = MembershipDAO.upsert(
        ws.id, user_id=42, role=MembershipRole.VIEWER, source="ldap"
    )
    assert created is True
    assert membership.source == "ldap"

    membership, created = MembershipDAO.upsert(
        ws.id, user_id=42, role=MembershipRole.ADMIN, source="ldap"
    )
    assert created is False
    assert membership.role == MembershipRole.ADMIN
    assert membership.source == "ldap"
