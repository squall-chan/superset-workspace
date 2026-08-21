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

"""Model-level tests: schema shape, defaults, constraints."""

from __future__ import annotations

from enterprise.workspaces.models import (
    AssetType,
    AuditLog,
    LdapGroupMap,
    Membership,
    MembershipRole,
    SLUG_PATTERN,
    Team,
    TeamMembership,
    TeamRole,
    Workspace,
    WorkspaceAsset,
    WorkspaceStatus,
)


def test_workspace_defaults(session):
    ws = Workspace(slug="prod-finance", title="Finance Production")
    session.add(ws)
    session.commit()
    assert ws.id is not None
    assert ws.status == WorkspaceStatus.ACTIVE
    assert ws.settings == {}
    assert ws.created_on is not None
    assert ws.changed_on is not None


def test_workspace_slug_unique(session):
    session.add(Workspace(slug="prod", title="Prod"))
    session.commit()
    import pytest
    from sqlalchemy.exc import IntegrityError

    session.add(Workspace(slug="prod", title="Prod duplicate"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_membership_unique_per_workspace_user(session):
    import pytest
    from sqlalchemy.exc import IntegrityError

    ws = Workspace(slug="ws-a", title="A")
    session.add(ws)
    session.commit()
    session.add(Membership(workspace_id=ws.id, user_id=1, role=MembershipRole.VIEWER))
    session.commit()
    session.add(Membership(workspace_id=ws.id, user_id=1, role=MembershipRole.ADMIN))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_membership_same_user_in_different_workspaces(session):
    ws_a = Workspace(slug="ws-a", title="A")
    ws_b = Workspace(slug="ws-b", title="B")
    session.add_all([ws_a, ws_b])
    session.commit()
    session.add(Membership(workspace_id=ws_a.id, user_id=7, role=MembershipRole.EDITOR))
    session.add(Membership(workspace_id=ws_b.id, user_id=7, role=MembershipRole.VIEWER))
    session.commit()
    assert session.query(Membership).filter(Membership.user_id == 7).count() == 2


def test_workspace_asset_link_and_unique(session):
    import pytest
    from sqlalchemy.exc import IntegrityError

    ws = Workspace(slug="ws-c", title="C")
    session.add(ws)
    session.commit()
    session.add(
        WorkspaceAsset(
            workspace_id=ws.id, asset_type=AssetType.DASHBOARD, asset_id=42
        )
    )
    session.commit()
    assert (
        session.query(WorkspaceAsset)
        .filter(WorkspaceAsset.asset_id == 42)
        .count()
        == 1
    )
    session.add(
        WorkspaceAsset(
            workspace_id=ws.id, asset_type=AssetType.DASHBOARD, asset_id=42
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_membership_cascade_on_workspace_delete(session):
    ws = Workspace(slug="ws-d", title="D")
    session.add(ws)
    session.commit()
    session.add(Membership(workspace_id=ws.id, user_id=3, role=MembershipRole.VIEWER))
    session.add(
        WorkspaceAsset(
            workspace_id=ws.id, asset_type=AssetType.CHART, asset_id=9
        )
    )
    session.commit()
    session.delete(ws)
    session.commit()
    assert session.query(Membership).filter(Membership.user_id == 3).count() == 0
    assert (
        session.query(WorkspaceAsset)
        .filter(WorkspaceAsset.asset_id == 9)
        .count()
        == 0
    )


def test_audit_log_append_only_shape(session):
    entry = AuditLog(
        actor_user_id=1,
        workspace_slug="ws-e",
        action="workspace.create",
        entity_type="workspace",
        entity_id=5,
        after={"slug": "ws-e"},
    )
    session.add(entry)
    session.commit()
    assert entry.id is not None
    assert entry.ts is not None


def test_team_model(session):
    team = Team(slug="data-platform", title="Data Platform")
    session.add(team)
    session.commit()
    assert team.id is not None
    ws = Workspace(slug="ws-f", title="F", team_id=team.id)
    session.add(ws)
    session.commit()
    assert ws.team_id == team.id


def test_team_new_columns(session):
    team = Team(
        slug="platform-ops",
        title="Platform Ops",
        default_workspace_role=MembershipRole.ADMIN,
    )
    session.add(team)
    session.commit()
    assert team.default_workspace_role == MembershipRole.ADMIN
    assert team.retire_policy == "detach"

    defaults = Team(slug="defaults-team", title="Defaults")
    session.add(defaults)
    session.commit()
    assert defaults.default_workspace_role is None
    assert defaults.retire_policy == "detach"


def test_team_membership_roundtrip_and_unique(session):
    import pytest
    from sqlalchemy.exc import IntegrityError

    team = Team(slug="team-one", title="Team One")
    session.add(team)
    session.commit()

    membership = TeamMembership(team_id=team.id, user_id=5, team_role=TeamRole.ADMIN)
    session.add(membership)
    session.commit()
    assert membership.id is not None
    assert membership.source == "manual"
    assert membership.created_on is not None
    assert membership.changed_on is not None
    assert membership.team.slug == "team-one"

    session.add(
        TeamMembership(team_id=team.id, user_id=5, team_role=TeamRole.MEMBER)
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_ldap_group_map_roundtrip(session):
    mapping = LdapGroupMap(
        group_dn="cn=data-team,ou=groups,dc=example,dc=com",
        team_slug="data-team",
    )
    session.add(mapping)
    session.commit()
    assert mapping.id is not None
    assert mapping.created_on is not None
    assert mapping.workspace_slug is None
    assert mapping.role is None


def test_membership_source_default(session):
    ws = Workspace(slug="ws-src", title="Src")
    session.add(ws)
    session.commit()
    membership = Membership(
        workspace_id=ws.id, user_id=9, role=MembershipRole.EDITOR
    )
    session.add(membership)
    session.commit()
    assert membership.source == "manual"


def test_slug_pattern():
    assert SLUG_PATTERN.match("prod-finance")
    assert SLUG_PATTERN.match("a")
    assert SLUG_PATTERN.match("finance-2026")
    assert not SLUG_PATTERN.match("Prod-Finance")
    assert not SLUG_PATTERN.match("prod finance")
    assert not SLUG_PATTERN.match("-prod")
    assert not SLUG_PATTERN.match("prod-")
    assert not SLUG_PATTERN.match("a" * 64)
