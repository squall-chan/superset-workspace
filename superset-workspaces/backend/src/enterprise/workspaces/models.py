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
SQLAlchemy models for the Workspaces extension.

All tables live in the Superset metadata database and are namespaced with the
``ws_`` prefix so they never collide with core FAB/Superset tables. Models
extend :class:`flask_appbuilder.Model` so the host's ``db.create_all()`` picks
them up at startup and the standard FAB session machinery applies.

The only cross-table references into the host schema are ``ab_user.id`` for
creators/members; those are plain integer columns (no FK, no ORM
relationship) so the extension stays decoupled from the host's User model
implementation.
"""

from __future__ import annotations

import re
from datetime import datetime

from flask_appbuilder import Model
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

#: JSON column type that uses native JSONB on PostgreSQL (the production
#: metadata DB) and falls back to generic JSON everywhere else (SQLite tests).
JsonType = JSONB().with_variant(JSON(), "sqlite")

#: Workspace slugs are URL/header-safe identifiers: lowercase alphanumerics
#: and hyphens, 1-63 chars, starting and ending with an alphanumeric character.
SLUG_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class WorkspaceStatus:
    """Allowed values for :attr:`Workspace.status`."""

    ACTIVE = "active"
    HIBERNATED = "hibernated"

    ALL = (ACTIVE, HIBERNATED)


class MembershipRole:
    """Allowed values for :attr:`Membership.role`."""

    VIEWER = "viewer"
    EDITOR = "editor"
    ADMIN = "admin"

    ALL = (VIEWER, EDITOR, ADMIN)


class TeamRole:
    """Allowed values for :attr:`TeamMembership.team_role`."""

    ADMIN = "admin"
    MEMBER = "member"

    ALL = (ADMIN, MEMBER)


class AssetType:
    """Core asset kinds that can be attached to a workspace."""

    DASHBOARD = "dashboard"
    CHART = "chart"
    DATASET = "dataset"
    DATABASE = "database"
    SAVED_QUERY = "saved_query"

    ALL = (DASHBOARD, CHART, DATASET, DATABASE, SAVED_QUERY)


def utcnow() -> datetime:
    """Naive UTC timestamp, matching Superset core's convention."""
    return datetime.utcnow()


class Team(Model):
    """Optional grouping level above workspaces (Preset parity, Phase 5)."""

    __tablename__ = "ws_teams"

    id = Column(Integer, primary_key=True)
    slug = Column(String(128), nullable=False, unique=True)
    title = Column(String(255), nullable=False)
    description = Column(Text)
    #: Default workspace role for users auto-joined to team workspaces.
    default_workspace_role = Column(String(16), nullable=True)
    #: What happens to team workspaces when the team is retired (detach/keep).
    retire_policy = Column(String(16), nullable=False, default="detach")
    created_on = Column(DateTime, default=utcnow, nullable=False)
    changed_on = Column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    memberships = relationship(
        "TeamMembership", back_populates="team", cascade="all, delete-orphan"
    )


class TeamMembership(Model):
    """A user's role within a team (team-scoped membership).

    ``source`` records whether the row was created manually or synced from
    LDAP, mirroring :attr:`Membership.source`.
    """

    __tablename__ = "ws_team_memberships"
    __table_args__ = (
        UniqueConstraint(
            "team_id", "user_id", name="uq_ws_team_membership_team_user"
        ),
    )

    id = Column(Integer, primary_key=True)
    team_id = Column(
        Integer,
        ForeignKey("ws_teams.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(Integer, nullable=False)
    team_role = Column(String(16), nullable=False)
    source = Column(String(16), nullable=False, default="manual")
    created_on = Column(DateTime, default=utcnow, nullable=False)
    changed_on = Column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    team = relationship("Team", back_populates="memberships")

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<TeamMembership team_id={self.team_id} "
            f"user_id={self.user_id} team_role={self.team_role!r}>"
        )


class LdapGroupMap(Model):
    """LDAP group DN -> team / workspace / global superset role.

    Exactly one of ``team_slug``/``workspace_slug`` must be set, or -- for a
    global superset vocabulary group -- neither may be set while ``role`` is
    set. ``role`` is required when ``workspace_slug`` is set. The invariants
    are validated in the DAO, not as database constraints.
    """

    __tablename__ = "ws_ldap_group_map"

    id = Column(Integer, primary_key=True)
    group_dn = Column(String(512), nullable=False, unique=True)
    team_slug = Column(String(128), nullable=True)
    workspace_slug = Column(String(128), nullable=True)
    role = Column(String(16), nullable=True)
    created_on = Column(DateTime, default=utcnow, nullable=False)

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<LdapGroupMap {self.group_dn!r} "
            f"team={self.team_slug!r} ws={self.workspace_slug!r}>"
        )


class Workspace(Model):
    """A logical workspace: the unit of isolation, membership and billing."""

    __tablename__ = "ws_workspaces"

    id = Column(Integer, primary_key=True)
    #: URL/header identifier, e.g. ``X-Workspace: prod-finance``
    slug = Column(String(128), nullable=False, unique=True)
    title = Column(String(255), nullable=False)
    description = Column(Text)
    status = Column(
        String(16),
        nullable=False,
        default=WorkspaceStatus.ACTIVE,
    )
    team_id = Column(Integer, ForeignKey("ws_teams.id"), nullable=True)
    #: Quotas / feature toggles, e.g. {"quotas": {"dashboards": 500}}
    settings = Column(JsonType, nullable=False, default=dict)
    created_by_fk = Column(Integer, None)
    updated_by_fk = Column(Integer, None)
    created_on = Column(DateTime, default=utcnow, nullable=False)
    changed_on = Column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    memberships = relationship(
        "Membership", back_populates="workspace", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Workspace slug={self.slug!r} status={self.status!r}>"


class Membership(Model):
    """Membership is the single source of truth for workspace access.

    FAB roles are *derived* from this table (``[WS:slug]:<role>``) by the
    role sync task; never edit FAB roles directly.
    """

    __tablename__ = "ws_memberships"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "user_id", name="uq_ws_membership_ws_user"
        ),
    )

    id = Column(Integer, primary_key=True)
    workspace_id = Column(
        Integer,
        ForeignKey("ws_workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(Integer, nullable=False)
    role = Column(
        String(16), nullable=False, default=MembershipRole.VIEWER
    )
    #: How the membership was created: manual or synced from LDAP.
    source = Column(String(16), nullable=False, default="manual")
    created_on = Column(DateTime, default=utcnow, nullable=False)
    changed_on = Column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    #: The workspace this membership grants access to. Only the membership
    #: side is declared; the host's User model is never referenced.
    workspace = relationship("Workspace", back_populates="memberships")

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<Membership workspace_id={self.workspace_id} "
            f"user_id={self.user_id} role={self.role!r}>"
        )


class WorkspaceAsset(Model):
    """Links a core asset (dashboard/chart/dataset/database) to a workspace.

    An association table (instead of FKs on core tables) keeps the host
    schema untouched and allows one asset to live in several workspaces.
    """

    __tablename__ = "ws_workspace_assets"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "asset_type",
            "asset_id",
            name="uq_ws_asset_ws_type_id",
        ),
        Index("ix_ws_assets_type_id", "asset_type", "asset_id"),
    )

    id = Column(Integer, primary_key=True)
    workspace_id = Column(
        Integer,
        ForeignKey("ws_workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    asset_type = Column(String(32), nullable=False)
    #: primary key of the core table (dashboards.id, slices.id, ...)
    asset_id = Column(Integer, nullable=False)
    created_on = Column(DateTime, default=utcnow, nullable=False)

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<WorkspaceAsset workspace_id={self.workspace_id} "
            f"type={self.asset_type!r} id={self.asset_id}>"
        )


class AuditLog(Model):
    """Append-only audit trail for workspace administration actions."""

    __tablename__ = "ws_audit_log"

    #: BIGINT on PostgreSQL (production), INTEGER on SQLite (tests) — SQLite
    #: only auto-increments ``INTEGER PRIMARY KEY`` (rowid alias).
    id = Column(
        BigInteger().with_variant(Integer(), "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    ts = Column(DateTime, default=utcnow, nullable=False)
    actor_user_id = Column(Integer, nullable=True)
    workspace_slug = Column(String(128), nullable=True, index=True)
    action = Column(String(64), nullable=False)
    entity_type = Column(String(32), nullable=True)
    entity_id = Column(Integer, nullable=True)
    before = Column(JsonType, nullable=True)
    after = Column(JsonType, nullable=True)
    ip = Column(String(45), nullable=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<AuditLog {self.action} ws={self.workspace_slug!r} t={self.ts}>"


__all__ = [
    "AssetType",
    "AuditLog",
    "JsonType",
    "LdapGroupMap",
    "Membership",
    "MembershipRole",
    "SLUG_PATTERN",
    "Team",
    "TeamMembership",
    "TeamRole",
    "Workspace",
    "WorkspaceAsset",
    "WorkspaceStatus",
    "utcnow",
]

